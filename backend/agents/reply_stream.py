"""从流式 JSON 里增量取出 `reply` 字段的文本。

## 为什么需要这个东西

对话回复的契约 `ConversationReply` 是结构化 JSON（规格第 17 章：Agent 一律输出
结构化结果）。而流式的意义是「边生成边出字」——两者在这里直接冲突：

- 要校验 `grounded_in` 与 `answered_from_data` 一致，必须拿到完整 JSON。
- 要让用户立刻看见字，就不能等完整 JSON。

折中方案是：**流式期间只把 `reply` 字段的内容推给前端**，同时在后台攒完整
文本；流结束后再解析、再校验。校验失败时前端已经显示了一些字，所以那条路径
必须能撤回（见 `chat_router` 的 `error` 事件）。

直接把原始 JSON 推给前端是不行的：用户会看见 `{"reply": "在。要接着` 这种东西
一个字一个字冒出来。

## 为什么不用现成的流式 JSON 库

需要的行为很窄：只要一个字段、只要它的解码后文本、要能容忍任意位置切断。
引一个增量 JSON 解析器进来，为的是它 95% 用不上的能力，而它对「半个转义序列」
的处理仍然要自己确认。这段代码 100 行、有穷举测试，比引依赖更容易讲清楚。
"""

from __future__ import annotations

from enum import Enum, auto

#: JSON 里 `\uXXXX` 转义的十六进制位数。
_UNICODE_ESCAPE_LENGTH = 4

#: 单字符转义表（JSON 规范 7 个）。
_SIMPLE_ESCAPES = {
    '"': '"',
    "\\": "\\",
    "/": "/",
    "b": "\b",
    "f": "\f",
    "n": "\n",
    "r": "\r",
    "t": "\t",
}


class _State(Enum):
    """状态机。刻意不合并状态：合并后「在找什么」要靠读代码推断。"""

    SEEKING_KEY = auto()
    SEEKING_COLON = auto()
    SEEKING_OPEN_QUOTE = auto()
    INSIDE_STRING = auto()
    DONE = auto()


class ReplyTextExtractor:
    """喂进 JSON 片段，吐出 `reply` 字段已确定的解码文本。

    用法：每收到一块就 `feed()`，它返回这一块带来的新增文本（可能为空串）。

    ## 只吐「已确定」的字符

    片段边界可能落在转义序列中间：`"a\\` 之后的下一块是 `n"` 还是 `\\"`，
    决定了当前这个反斜杠是换行还是字面反斜杠。所以未闭合的转义要留在缓冲里，
    等下一块到了再决定 —— **宁可晚一块出字，不能出错字**。
    """

    def __init__(self, field: str = "reply") -> None:
        #: 找的是 `"reply"` 这个键，带引号 —— 不带引号会匹配到 `reply` 出现在
        #: 别的字符串值里的情况（例如 `{"note": "see reply below"}`）。
        self._needle = f'"{field}"'
        self._state = _State.SEEKING_KEY
        #: 尚未处理完的输入。跨块的键名、转义序列都靠它接续。
        self._pending = ""
        self._escaping = False
        #: 已经读到的 `\uXXXX` 十六进制位。
        self._unicode_digits = ""
        #: 是否正处在一个 `\uXXXX` 里。
        #:
        #: **不能用 `_unicode_digits` 非空来代替这个标志。** 刚吃掉 `\u`、
        #: 还没读到任何一位时它是空串，与「不在转义里」完全无法区分 ——
        #: 于是 `\u` 与 `4e2d` 分在两块时，第二块的 `4` 会被当成普通字符
        #: 直接吐出去，回复里出现 `4e2d` 这种字面量。
        self._in_unicode = False
        #: 扣在手里的高代理码位（见 `_decode_code_point`）。
        self._high_surrogate: int | None = None

    @property
    def finished(self) -> bool:
        """`reply` 的闭合引号是否已经出现。"""
        return self._state is _State.DONE

    def feed(self, chunk: str) -> str:
        """吃进一块，返回本块产生的新增回复文本。"""
        if self._state is _State.DONE or not chunk:
            return ""

        self._pending += chunk
        emitted: list[str] = []

        while True:
            if self._state is _State.SEEKING_KEY:
                if not self._seek_key():
                    break
            elif self._state is _State.SEEKING_COLON:
                if not self._seek_colon():
                    break
            elif self._state is _State.SEEKING_OPEN_QUOTE:
                if not self._seek_open_quote():
                    break
            elif self._state is _State.INSIDE_STRING:
                emitted.append(self._consume_string())
                break
            else:
                break

        return "".join(emitted)

    # ---------- 各状态 ----------

    def _seek_key(self) -> bool:
        """找 `"reply"`。找到则前进，否则保留可能是半个键名的尾巴。"""
        index = self._pending.find(self._needle)
        if index < 0:
            #: 键名可能被切断，保留末尾 len(needle)-1 个字符等下一块接上。
            keep = len(self._needle) - 1
            if keep > 0:
                self._pending = self._pending[-keep:]
            return False
        self._pending = self._pending[index + len(self._needle) :]
        self._state = _State.SEEKING_COLON
        return True

    def _seek_colon(self) -> bool:
        stripped = self._pending.lstrip()
        if not stripped:
            self._pending = ""
            return False
        if not stripped.startswith(":"):
            #: 键后面不是冒号 —— 这份 JSON 不合法，交给流结束后的正式解析去报错，
            #: 这里停下不再吐字（吐出来的会是错位的内容）。
            self._state = _State.DONE
            return False
        self._pending = stripped[1:]
        self._state = _State.SEEKING_OPEN_QUOTE
        return True

    def _seek_open_quote(self) -> bool:
        stripped = self._pending.lstrip()
        if not stripped:
            self._pending = ""
            return False
        if not stripped.startswith('"'):
            #: 值不是字符串（null、数字……）。同上，不吐字。
            self._state = _State.DONE
            return False
        self._pending = stripped[1:]
        self._state = _State.INSIDE_STRING
        return True

    def _consume_string(self) -> str:
        """吃掉字符串内容直到闭合引号或本块用尽。

        **`self._pending` 只在本方法里改。** 早先的写法让
        `_consume_unicode` 也去改它，而这里仍在用改之前那份局部副本
        遍历 —— 两个地方各持一份「还没处理的输入」，一旦转义序列跨块，
        位置就会错开。所以现在的分工是：辅助方法只算索引，不碰状态里的缓冲。
        """
        out: list[str] = []
        index = 0
        text = self._pending

        while index < len(text):
            char = text[index]

            #: 半个 `\uXXXX` 的续传，或刚读到 `\u` 的开头。
            if self._in_unicode or (self._escaping and char == "u"):
                index = self._consume_unicode(text, index, out)
                if index < 0:
                    #: 四位十六进制被切断。已吐的字有效，剩下的等下一块。
                    self._pending = ""
                    return "".join(out)
                continue

            if self._escaping:
                #: 未知转义（例如 `\x`）按 JSON 规范是非法的。这里原样保留该
                #: 字符而不是抛错：抛错会让整段回复卡住，而正式解析在流结束后
                #: 一定会报同一个错，报错的位置也更准。
                out.append(_SIMPLE_ESCAPES.get(char, char))
                self._escaping = False
                index += 1
                continue

            if char == "\\":
                self._escaping = True
                index += 1
                continue

            if char == '"':
                self._pending = text[index + 1 :]
                self._state = _State.DONE
                return "".join(out) + self._flush_pending_surrogate()

            out.append(char)
            index += 1

        self._pending = ""
        return "".join(out)

    def _consume_unicode(self, text: str, index: int, out: list[str]) -> int:
        """处理一个 `\\uXXXX`，返回新的索引；位数不够时返回 -1。

        只算索引、只往 `out` 追加，**不碰 `self._pending`**（理由见
        `_consume_string`）。
        """
        if self._escaping and not self._in_unicode and text[index] == "u":
            self._escaping = False
            self._in_unicode = True
            self._unicode_digits = ""
            index += 1

        while index < len(text) and len(self._unicode_digits) < _UNICODE_ESCAPE_LENGTH:
            self._unicode_digits += text[index]
            index += 1

        if len(self._unicode_digits) < _UNICODE_ESCAPE_LENGTH:
            return -1

        digits = self._unicode_digits
        self._unicode_digits = ""
        self._in_unicode = False
        try:
            code_point = int(digits, 16)
        except ValueError:
            #: 不是合法十六进制。同「未知转义」的理由，原样保留。
            out.append(f"\\u{digits}")
            return index

        out.append(self._decode_code_point(code_point))
        return index

    def _decode_code_point(self, code_point: int) -> str:
        """把码位转成字符，并把代理对的两半拼起来。

        BMP 之外的字符（表情、部分生僻字）在 JSON 里写成**两个** `\\uXXXX`：
        高代理 + 低代理。单独一半不是合法字符，直接 `chr()` 出来推给前端会
        变成乱码。所以高代理先扣在手里，等低代理到了再合成。
        """
        if 0xD800 <= code_point <= 0xDBFF:
            self._high_surrogate = code_point
            return ""

        high = self._high_surrogate
        if high is not None:
            self._high_surrogate = None
            if 0xDC00 <= code_point <= 0xDFFF:
                combined = 0x10000 + ((high - 0xD800) << 10) + (code_point - 0xDC00)
                return chr(combined)
            #: 高代理后面跟了个不是低代理的东西 —— 这份 JSON 本身有问题。
            #: 两个都原样保留，让流结束后的正式解析去报错。
            return f"\\u{high:04x}" + chr(code_point)

        return chr(code_point)

    def _flush_pending_surrogate(self) -> str:
        """字符串结束时手上还扣着半个代理对，说明这份 JSON 不完整。"""
        high = self._high_surrogate
        if high is None:
            return ""
        self._high_surrogate = None
        return f"\\u{high:04x}"
