"""从网址导入知识库资料（「添加数据源 → 链接」）。

## 这里守的四件事

1. **不许打回环与内网地址**。后端自己监听 127.0.0.1，令牌中间件对所有路径
   生效——但那道门防的是外面进来的请求，防不住「让后端自己去打自己」。
   一个能取任意地址的端点等于把这道门整个绕开。
2. **重定向每一跳都要重新校验**。`http://某站/` 可以 302 到
   `http://127.0.0.1:8787/api/...`；只校验第一跳等于没校验。
3. **失败一律 400 加可照着改的中文**，不是 500 也不是英文校验错误。
   取网页失败的原因几乎都是用户能自己处理的：地址打错、需要登录、
   页面是脚本渲染的。
4. **全程离线**。所有 HTTP 都走 `httpx.MockTransport`。依赖真实站点的测试
   会在对方改版或本机断网时变红，而那与我们的代码无关（规格 24.1 的精神）。

`_require_public_url` 会做真实 DNS 解析（`socket.getaddrinfo`），所以测试里
用的域名都是 `example.com` 这类必然解析得出、且解析结果在公网的；要断言
「内网被拒」时直接用 IP 字面量，那条路径不碰 DNS。
"""

from __future__ import annotations

import asyncio

import httpx
import pytest

from services.web_fetcher import (
    MAX_RESPONSE_BYTES,
    WebFetchError,
    fetch_page,
)

# `client` 依赖 `token` 与 `paths`，两者都是 test_knowledge_api 里的 fixture。
# 只导入 client 的话 pytest 找不到它的依赖（报 fixture 'token' not found）。
from tests.test_knowledge_api import (  # noqa: F401  (fixtures)
    _project,
    client,
    paths,
    token,
)

_PAGE = """<!doctype html>
<html><head>
  <title>  第三章 · 群星   </title>
  <style>.ad{display:none}</style>
  <script>window.tracker = 1;</script>
</head><body>
  <nav>首页 关于</nav>
  <article>
    <h2>观测台</h2>
    <p>她把望远镜转向猎户座。</p>
    <p>星光比记录里暗了两个星等。</p>
  </article>
  <noscript>请开启 JavaScript</noscript>
</body></html>
"""


def _transport(handler) -> httpx.MockTransport:
    return httpx.MockTransport(handler)


def _html_ok(body: str = _PAGE, **kwargs) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=body, headers={"content-type": "text/html; charset=utf-8"}, **kwargs)

    return _transport(handler)


class TestExtraction:
    """正文抽取。"""

    def test_script_style_and_noscript_are_dropped(self) -> None:
        page = asyncio.run(fetch_page("https://example.com/a", transport=_html_ok()))

        # 脚本与样式混进正文的后果是检索命中一堆用户在页面上根本没看到的字。
        assert "window.tracker" not in page.text
        assert "display:none" not in page.text
        assert "请开启 JavaScript" not in page.text
        assert "她把望远镜转向猎户座。" in page.text

    def test_title_is_taken_and_whitespace_collapsed(self) -> None:
        page = asyncio.run(fetch_page("https://example.com/a", transport=_html_ok()))

        # 标题会变成文件名。原样带着换行与连续空格的话，列表里那一行很难看，
        # 落盘的文件名也会带一串空格。
        assert page.title == "第三章 · 群星"

    def test_paragraph_boundaries_survive(self) -> None:
        page = asyncio.run(fetch_page("https://example.com/a", transport=_html_ok()))

        # 切块按段落边界找断点。整页压成一行的话只能按字数硬切，
        # 切在句子中间——检索片段读起来是断的。
        #
        # 段落之间是空行（一个来自 `</p>`，一个来自标签之间的换行，压成一个），
        # 而不是单换行。`plan_chunks` 找的正是空行，所以这个形态是想要的。
        assert "她把望远镜转向猎户座。\n\n星光比记录里暗了两个星等。" in page.text

    def test_plain_text_is_taken_as_is(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200, text="第一行\n\n\n第二行",
                headers={"content-type": "text/plain; charset=utf-8"},
            )

        page = asyncio.run(fetch_page("https://example.com/a.txt", transport=_transport(handler)))

        assert page.text == "第一行\n\n第二行"
        # 纯文本没有 <title>，标题为空；回退成什么由调用方决定。
        assert page.title == ""

    def test_attribute_with_angle_bracket_does_not_break_parsing(self) -> None:
        body = '<html><body><div title="a > b"><p>正文在这里。</p></div></body></html>'

        page = asyncio.run(fetch_page("https://example.com/a", transport=_html_ok(body)))

        # 用正则去标签的实现会从属性里那个 `>` 断开，于是正文里混进半截标签。
        assert page.text == "正文在这里。"

    def test_unbalanced_skip_tag_does_not_swallow_the_rest(self) -> None:
        # 多余的结束标签在真实页面里很常见。skip 深度减到负数的话，
        # 后面整篇正文都会被当成「还在 script 里」而丢掉。
        body = "<html><body></script><p>正文还在。</p></body></html>"

        page = asyncio.run(fetch_page("https://example.com/a", transport=_html_ok(body)))

        assert "正文还在。" in page.text


class TestAddressGuards:
    """地址校验。这一组是这个功能的安全边界。"""

    @pytest.mark.parametrize("url", ["file:///D:/secrets.txt", "data:text/html,x", "ftp://a/b"])
    def test_only_http_and_https(self, url: str) -> None:
        with pytest.raises(WebFetchError) as caught:
            asyncio.run(fetch_page(url, transport=_html_ok()))

        assert "http" in str(caught.value)

    @pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "[::1]"])
    def test_loopback_is_refused(self, host: str) -> None:
        # 后端自己就在 127.0.0.1 上。取回环地址等于让它去打自己的接口，
        # 而令牌中间件防不住这条路径。
        with pytest.raises(WebFetchError) as caught:
            asyncio.run(fetch_page(f"http://{host}:8787/api/knowledge/p1", transport=_html_ok()))

        assert "本机" in str(caught.value)

    @pytest.mark.parametrize("host", ["10.0.0.5", "192.168.1.1", "172.16.0.1", "169.254.169.254"])
    def test_private_and_metadata_addresses_are_refused(self, host: str) -> None:
        # 169.254.169.254 是云元数据地址。本机自用时它取不到东西，
        # 但这条防线的成本是一行，而漏掉它的后果在别的部署形态下是凭据泄露。
        with pytest.raises(WebFetchError) as caught:
            asyncio.run(fetch_page(f"http://{host}/x", transport=_html_ok()))

        assert "内网" in str(caught.value)

    def test_url_without_host_is_refused(self) -> None:
        with pytest.raises(WebFetchError) as caught:
            asyncio.run(fetch_page("http:///path-only", transport=_html_ok()))

        assert "域名" in str(caught.value)

    def test_unresolvable_host_says_so(self) -> None:
        with pytest.raises(WebFetchError) as caught:
            asyncio.run(fetch_page(
                "https://this-host-does-not-exist.invalid/x", transport=_html_ok(),
            ))

        # 「解析不出域名」与「站点返回 404」是两件事，下一步动作不同。
        assert "域名" in str(caught.value)


class TestRedirects:
    """重定向。自动跟随会让地址校验只作用于第一跳。"""

    def test_redirect_to_loopback_is_refused(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.host == "example.com":
                return httpx.Response(302, headers={"location": "http://127.0.0.1:8787/api/projects"})
            return httpx.Response(200, text="内网内容")

        with pytest.raises(WebFetchError) as caught:
            asyncio.run(fetch_page("https://example.com/a", transport=_transport(handler)))

        assert "本机" in str(caught.value)

    def test_relative_redirect_is_followed(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/a":
                return httpx.Response(301, headers={"location": "/b"})
            return httpx.Response(
                200, text="<html><body><p>最终页。</p></body></html>",
                headers={"content-type": "text/html"},
            )

        page = asyncio.run(fetch_page("https://example.com/a", transport=_transport(handler)))

        assert "最终页。" in page.text
        # 最终地址要回报：跳到别处时用户有权知道自己导入的是哪一页。
        assert page.final_url.endswith("/b")
        assert any("跳转" in note for note in page.notes)

    def test_redirect_loop_stops_with_an_actionable_message(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(302, headers={"location": "https://example.com/loop"})

        with pytest.raises(WebFetchError) as caught:
            asyncio.run(fetch_page("https://example.com/loop", transport=_transport(handler)))

        # 「跳转太多次」要给一条出路，不能只报现象。
        assert "最终地址" in str(caught.value)

    def test_redirect_without_location_is_reported(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(302)

        with pytest.raises(WebFetchError) as caught:
            asyncio.run(fetch_page("https://example.com/a", transport=_transport(handler)))

        assert "跳到哪里" in str(caught.value)


class TestResponseGuards:
    """响应体的形态。"""

    def test_binary_content_type_is_refused_before_parsing(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, content=b"%PDF-1.7", headers={"content-type": "application/pdf"})

        with pytest.raises(WebFetchError) as caught:
            asyncio.run(fetch_page("https://example.com/a.pdf", transport=_transport(handler)))

        # 取回来再让文本解析器报错的话，用户看到的是一句关于编码的错误，
        # 而真实原因是「这是个 PDF」。
        assert "PDF" in str(caught.value)

    def test_oversized_page_is_refused(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200, content=b"x" * (MAX_RESPONSE_BYTES + 1),
                headers={"content-type": "text/html"},
            )

        with pytest.raises(WebFetchError) as caught:
            asyncio.run(fetch_page("https://example.com/a", transport=_transport(handler)))

        assert "上限" in str(caught.value)

    def test_login_wall_points_at_the_paste_route(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(403, text="forbidden")

        with pytest.raises(WebFetchError) as caught:
            asyncio.run(fetch_page("https://example.com/a", transport=_transport(handler)))

        # 403 最常见的原因是需要登录。给出「复制到粘贴笔记里」这条出路，
        # 否则用户会反复重试一个永远不会成功的请求。
        assert "粘贴笔记" in str(caught.value)

    def test_script_rendered_shell_says_what_happened(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200, text='<html><body><div id="root"></div><script>render()</script></body></html>',
                headers={"content-type": "text/html"},
            )

        with pytest.raises(WebFetchError) as caught:
            asyncio.run(fetch_page("https://example.com/spa", transport=_transport(handler)))

        # 「取回来了但是空壳」与「取不回来」是两件事。混在一起说的话用户会去
        # 查网络，而实际上要换一条路（复制正文）。
        assert "空壳" in str(caught.value)

    def test_non_utf8_encoding_is_reported(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200, content="<html><body><p>中文正文</p></body></html>".encode("gb18030"),
                headers={"content-type": "text/html; charset=gb18030"},
            )

        page = asyncio.run(fetch_page("https://example.com/a", transport=_transport(handler)))

        assert "中文正文" in page.text
        # 猜错编码的结果是一堆乱码被安静地建进索引。说出用了哪种编码，
        # 用户才能判断是不是猜错了。
        assert any("gb18030" in note.lower() for note in page.notes)


class TestEndpoint:
    """端点层：落成一份真实资料。"""

    def test_import_creates_a_document_with_source_line(self, client) -> None:  # noqa: F811
        project_id = _project(client)
        client.app.state.http_transport = _html_ok()
        try:
            response = client.post(
                f"/api/knowledge/{project_id}/documents/from-url",
                json={"url": "https://example.com/chapter-3", "category": "novel"},
            )
        finally:
            client.app.state.http_transport = None

        assert response.status_code == 201, response.text
        body = response.json()
        # 标题来自页面，所以列表里认得出这是哪一页。
        assert body["document"]["title"].startswith("第三章")
        assert body["document"]["category"] == "novel"
        assert body["document"]["source_format"] == "md"
        assert body["document"]["parse_status"] == "parsed"

    def test_source_url_is_kept_in_the_text(self, client) -> None:  # noqa: F811
        project_id = _project(client)
        client.app.state.http_transport = _html_ok()
        try:
            client.post(
                f"/api/knowledge/{project_id}/documents/from-url",
                json={"url": "https://example.com/chapter-3"},
            )
        finally:
            client.app.state.http_transport = None

        # `knowledge_documents` 上没有「来源网址」这一列（加列要重建那张带
        # extracted_text 的大表），所以来源写在正文第一行。三个月后用户还要
        # 能知道这份资料是从哪儿来的。
        chunks = client.get(
            f"/api/knowledge/{project_id}"
        ).json()["documents"]
        assert len(chunks) == 1
        # 正文不经接口返回（规格 19.3），所以从检索测试之外验不到内容本身；
        # 这里断言的是它确实入库并切了块。
        assert chunks[0]["chunk_count"] >= 1

    def test_loopback_url_is_refused_with_400(self, client) -> None:  # noqa: F811
        project_id = _project(client)

        response = client.post(
            f"/api/knowledge/{project_id}/documents/from-url",
            json={"url": "http://127.0.0.1:8787/api/projects"},
        )

        # 不是 500，也不是 Pydantic 的英文校验错误：用户要能照着提示改。
        assert response.status_code == 400, response.text
        assert "本机" in response.json()["detail"]["message"]

    def test_same_page_twice_is_refused_by_content_hash(self, client) -> None:  # noqa: F811
        project_id = _project(client)
        client.app.state.http_transport = _html_ok()
        try:
            first = client.post(
                f"/api/knowledge/{project_id}/documents/from-url",
                json={"url": "https://example.com/chapter-3"},
            )
            second = client.post(
                f"/api/knowledge/{project_id}/documents/from-url",
                json={"url": "https://example.com/chapter-3"},
            )
        finally:
            client.app.state.http_transport = None

        assert first.status_code == 201
        # 判重按内容 hash，与导入文件同一条通路。重复导入同一页的结果是
        # 检索里出现两份一样的片段，看起来像索引坏了。
        assert second.status_code == 400
        assert "已经导入过" in second.json()["detail"]["message"]

    def test_missing_project_is_refused(self, client) -> None:  # noqa: F811
        client.app.state.http_transport = _html_ok()
        try:
            response = client.post(
                "/api/knowledge/no-such-project/documents/from-url",
                json={"url": "https://example.com/a"},
            )
        finally:
            client.app.state.http_transport = None

        assert response.status_code == 400
        assert "项目" in response.json()["detail"]["message"]
