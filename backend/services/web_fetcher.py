"""从一个网址取回可导入的正文（知识库的「添加链接」）。

## 为什么这件事放在后端做

前端在 Tauri 的 webview 里，取任意站点会撞上 CSP 与 CORS —— 而放宽那两者是
交接文档明令禁止的第一条。后端没有这两道限制，而且能在真正连接之前先校验
目标地址。

## 这是本项目里唯一一处「主动访问用户给的地址」

其余所有出网请求打的都是用户在设置里配好的 Provider。这里的地址来自一个
输入框，所以按不可信输入对待：

- **只允许 http / https**。`file://` 能读本机文件，`data:` 能绕过体积判断。
- **拒绝回环与内网地址**。后端自己监听 127.0.0.1，令牌中间件对所有路径生效
  （`utils.auth.PUBLIC_PATHS` 是空集合）—— 但那道门防的是外面进来的请求，
  防不住「让后端自己去打自己」。云元数据地址（169.254.169.254）同理。
- **重定向不交给 httpx 自动跟**：`http://某站/` 可以 302 到
  `http://127.0.0.1:8787/api/...`，自动跟随会让上面那道校验只作用于第一跳。
  这里手动跟，每一跳都重新校验。

残留的口子是 DNS rebinding：校验用的是一次解析结果，httpx 连接时会再解析
一次，两次之间地址可以变。要堵它得自己连到已校验的 IP 再改 Host 头，
而那会破坏 TLS 的证书校验。本机自用工具上这个代价不值，所以如实记在这里，
不假装堵住了。

## 为什么不引入 readability / trafilatura

它们能把正文从导航与广告里挑出来，质量确实更好。但两者都要按规格 9.10 精确
锁版本并说明选型，属独立一步；而标准库的 `html.parser` 已经够用到「拿一篇
网页文章当参考资料」这个用途 —— 挑不干净的代价是块里混进几行导航文字，
检索时会被当成低相关度的噪声，不会造成错误结论。
"""

from __future__ import annotations

import ipaddress
import socket
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

import httpx

#: 取网页的超时。比模型请求短得多：一个正常的网页几秒内就该有响应，
#: 等更久通常意味着地址写错了或者站点不可达，而用户在等这个结果。
DEFAULT_TIMEOUT_SECONDS = 15.0

#: 最多跟几跳重定向。三跳足够覆盖 http→https、加尾斜杠、换域名这三种常见跳转；
#: 再多基本只有重定向环。
MAX_REDIRECTS = 3

#: 响应体上限。HTML 比正文膨胀几倍，5 MB 的 HTML 大约对应几十万字正文，
#: 已经远超「一篇文章」的合理体积。超了就停，不整份读进内存。
MAX_RESPONSE_BYTES = 5 * 1024 * 1024

#: 允许的 content-type 前缀。二进制类型（PDF、图片、压缩包）在这里直接拒掉，
#: 而不是取回来再让解析器报一个看不懂的错。
_ALLOWED_CONTENT_TYPES = ("text/html", "text/plain", "text/markdown", "application/xhtml")

#: 这些标签里的内容不是正文。`template` 与 `noscript` 里常放整段备用 UI，
#: 混进正文会让检索命中一堆用户在页面上根本没看到的文字。
_SKIP_TAGS = frozenset({"script", "style", "noscript", "template", "svg", "head"})

#: 这些标签结束时补一个换行。切块是按段落边界找断点的（`plan_chunks`），
#: 不补换行的话整页会变成一行，切块只能按字数硬切，切在句子中间。
_BLOCK_TAGS = frozenset({
    "p", "div", "section", "article", "header", "footer", "li", "tr", "br",
    "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "pre", "table", "ul", "ol",
})


class WebFetchError(ValueError):
    """取网页失败。消息是面向用户的中文（规格 23.1）。"""


@dataclass(slots=True)
class FetchedPage:
    """取回并抽好正文的一页。"""

    #: 页面标题。取不到时是空串，由调用方决定回退成什么。
    title: str
    #: 抽出来的正文。
    text: str
    #: 最终地址（跟完重定向之后）。要回报给用户：跳转到别处时他有权知道。
    final_url: str
    #: 过程中做了什么处理。与 `parse_text_file` 的 notes 同一个用途。
    notes: list[str] = field(default_factory=list)


class _TextExtractor(HTMLParser):
    """把 HTML 抽成纯文本，顺手拿标题。

    不用正则去标签：`<div title="a > b">` 这种属性里带 `>` 的写法会让正则从
    错误的位置断开，结果是正文里混进半截标签。标准库的解析器认得属性。
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title = ""
        self._parts: list[str] = []
        self._skip_depth = 0
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIP_TAGS:
            self._skip_depth += 1
        elif tag == "title":
            self._in_title = True
        elif tag == "br":
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIP_TAGS:
            # 不减到负数：格式不规范的页面会有多余的结束标签，
            # 减穿之后后面整段正文都会被当成「在 skip 区里」而丢掉。
            self._skip_depth = max(0, self._skip_depth - 1)
        elif tag == "title":
            self._in_title = False
        if tag in _BLOCK_TAGS:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
            return
        if self._skip_depth > 0:
            return
        self._parts.append(data)

    def text(self) -> str:
        return "".join(self._parts)


def _collapse(text: str) -> str:
    """压掉 HTML 排版留下的空白，但保留段落边界。

    抽出来的文本里每个缩进的标签都留下一串空格与换行。不压的话「字数」这个
    数字会虚高好几倍 —— 而用户是拿它判断「这一页取全了吗」的。
    """
    lines = [line.strip() for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    kept: list[str] = []
    for line in lines:
        if line == "":
            # 连续空行压成一个：段落之间留一行就够，多了只是让切块少装内容。
            if kept and kept[-1] != "":
                kept.append("")
        else:
            kept.append(" ".join(line.split()))
    return "\n".join(kept).strip()


def _require_public_url(url: str) -> str:
    """校验一个地址能不能取。返回规范化后的地址。

    Raises:
        WebFetchError: 协议不对、没有主机名、解析不出地址、或指向回环 / 内网。
    """
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https"):
        raise WebFetchError(
            f"只能导入 http / https 的网址（这个是 {parsed.scheme or '（没有协议）'}）。"
            "本机文件请用「导入文件」，不要用 file:// 地址。"
        )
    host = parsed.hostname
    if host is None or host == "":
        raise WebFetchError("这个网址里没有域名，取不到内容。请把完整地址粘进来。")

    try:
        # 解析出全部地址一起看：一个域名可以同时有公网 A 记录与内网 AAAA 记录，
        # 只看第一条会漏。
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80))
    except socket.gaierror as exc:
        raise WebFetchError(
            f"解析不出「{host}」这个域名。请检查地址有没有打错，以及本机能不能上网。"
        ) from exc

    for info in infos:
        raw_ip = info[4][0]
        try:
            address = ipaddress.ip_address(raw_ip)
        except ValueError:  # pragma: no cover —— getaddrinfo 不会给出非法地址
            continue
        # `is_private` 已经覆盖了回环、链路本地（含 169.254.169.254 云元数据）、
        # 内网三段。单独列出来只是为了错误文案能说清是哪一类。
        if address.is_loopback:
            raise WebFetchError(
                f"「{host}」指向本机（{raw_ip}），不能作为导入来源。"
                "这个地址上跑的是本程序自己的接口，不是网页资料。"
            )
        if address.is_private or address.is_link_local or address.is_reserved:
            raise WebFetchError(
                f"「{host}」指向内网地址（{raw_ip}），不能作为导入来源。"
                "只能导入公网上的网页。局域网里的文档请先存成 .txt 或 .md 再导入。"
            )
    return parsed.geturl()


async def fetch_page(
    url: str,
    *,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    transport: httpx.AsyncBaseTransport | None = None,
) -> FetchedPage:
    """取一个网址的正文。

    Args:
        transport: 测试注入 `httpx.MockTransport`，全程无网络。与
            `providers` 那几个模块同一个注入口。

    Raises:
        WebFetchError: 地址不合法、不可达、类型不对、体积超限、或页面没有正文。
    """
    current = _require_public_url(url)
    notes: list[str] = []
    # 先置 None 再赋值，而不是靠「循环至少跑一次」推断它一定被绑上。
    # 后者是对的，但读代码的人得先数一遍 MAX_REDIRECTS + 1 才能确信。
    response: httpx.Response | None = None

    async with httpx.AsyncClient(
        timeout=timeout_seconds,
        transport=transport,
        # 自动跟随会让 `_require_public_url` 只作用于第一跳。见模块文档。
        follow_redirects=False,
        headers={
            # 带一个说明身份的 UA。不带的话相当多的站点直接返回 403，
            # 而那个 403 看起来像「这篇文章需要登录」——一个错误的排查方向。
            "user-agent": "NovelOSDesktop/1.0 (local knowledge import)",
            "accept": "text/html,text/plain;q=0.9,*/*;q=0.1",
        },
    ) as client:
        for hop in range(MAX_REDIRECTS + 1):
            try:
                response = await client.get(current)
            except httpx.TimeoutException as exc:
                raise WebFetchError(
                    f"取这个网址超时（超过 {timeout_seconds:.0f} 秒）。"
                    "可以稍后重试；如果这个站点一直很慢，先在浏览器里把正文存成 .txt 再导入。"
                ) from exc
            except httpx.HTTPError as exc:
                raise WebFetchError(
                    f"连不上这个网址（{exc}）。请检查地址与本机网络。"
                ) from exc

            if response.status_code in (301, 302, 303, 307, 308):
                location = response.headers.get("location")
                if location is None:
                    raise WebFetchError(
                        f"这个网址返回了 {response.status_code} 跳转，但没有说跳到哪里。"
                        "这通常是站点自己的问题，可以直接在浏览器里打开它再存成文件。"
                    )
                if hop == MAX_REDIRECTS:
                    raise WebFetchError(
                        f"跳转超过 {MAX_REDIRECTS} 次还没到最终页面，已停止。"
                        "请把浏览器地址栏里的最终地址粘进来。"
                    )
                # 相对地址要基于当前地址补全；每一跳都重新校验。
                current = _require_public_url(urljoin(current, location))
                notes.append(f"跟随跳转到 {current}。")
                continue
            break

    if response is None:  # pragma: no cover —— 循环至少执行一次
        raise WebFetchError("没有取到任何响应。请重试。")

    if response.status_code >= 400:
        raise WebFetchError(
            f"这个网址返回 {response.status_code}。"
            + (
                "多数情况是这篇内容需要登录才能看 —— 请在浏览器里打开它，"
                "把正文复制到「粘贴笔记」里，或者存成 .txt 再导入。"
                if response.status_code in (401, 403, 404, 451)
                else "站点当前不可用，可以稍后重试。"
            )
        )

    content_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
    if content_type != "" and not content_type.startswith(_ALLOWED_CONTENT_TYPES):
        raise WebFetchError(
            f"这个地址返回的是 {content_type}，不是网页或纯文本。"
            "PDF、Word、图片都需要先转成 .txt 或 .md 再导入。"
        )

    raw = response.content
    if len(raw) > MAX_RESPONSE_BYTES:
        raise WebFetchError(
            f"这一页有 {len(raw) / 1024 / 1024:.1f} MB，超过 "
            f"{MAX_RESPONSE_BYTES // 1024 // 1024} MB 的上限。"
            "请只导入正文部分。"
        )
    if not raw:
        raise WebFetchError("这个地址返回的内容是空的，没有可导入的正文。")

    # 让 httpx 按响应头与 BOM 判编码；它猜不出时才回退。中文站点仍有不少
    # GBK 而 content-type 里不写 charset，所以要说出实际用了哪种编码。
    text = response.text
    if response.encoding is not None and response.encoding.lower() not in ("utf-8", "utf8"):
        notes.append(f"按 {response.encoding} 解码（站点没有声明 UTF-8）。")

    title = ""
    if content_type.startswith(("text/html", "application/xhtml")) or content_type == "":
        extractor = _TextExtractor()
        extractor.feed(text)
        extractor.close()
        title = " ".join(extractor.title.split())
        body = _collapse(extractor.text())
        notes.append("已去掉 HTML 标签、脚本与样式，只留正文。")
    else:
        body = _collapse(text)

    if body == "":
        raise WebFetchError(
            "这一页取回来了，但抽不出正文。"
            "这类页面的内容通常是打开后由脚本再去取的，我们只拿到了一个空壳。"
            "请在浏览器里打开它，把正文复制到「粘贴笔记」里。"
        )

    return FetchedPage(title=title, text=body, final_url=current, notes=notes)
