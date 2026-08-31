"""导出件下载接口。

浏览器模式下「导出」只返回一个磁盘路径是不够的——页面点不开 `D:\\...`。
这个接口把导出件作为文件端出去，于是浏览器里一步到位。

## 这里守的是安全边界，不只是功能

下载接口的入参会被拼进文件路径，是典型的路径穿越入口。而这台机器的
导出目录旁边放着全部书稿、备份和 DPAPI 加密的密钥。所以除了「能下载」，
下面逐条钉死：只认 32 位十六进制的 archive_id、穿越串直接 400、
指向目录外的符号链接不给下、没有令牌一律拒绝。
"""

from __future__ import annotations

import zipfile
from pathlib import Path

from fastapi.testclient import TestClient

from main import create_app
from utils.paths import RuntimePaths

TOKEN = "export-download-test-token"


def _client(temp_data_dir: Path) -> tuple[TestClient, RuntimePaths]:
    paths = RuntimePaths.resolve(str(temp_data_dir))
    return TestClient(create_app(TOKEN, paths)), paths


def _headers() -> dict[str, str]:
    return {"X-Novel-OS-Token": TOKEN}


def _export(client: TestClient, title: str = "下载验收") -> dict:
    created = client.post("/api/projects", headers=_headers(), json={"title": title})
    assert created.status_code == 201, created.text
    exported = client.post(
        f"/api/projects/{created.json()['project_id']}/export", headers=_headers()
    )
    assert exported.status_code == 200, exported.text
    return exported.json()


class TestDownloadWorks:
    def test_downloads_the_same_zip_that_export_wrote(self, temp_data_dir: Path) -> None:
        """下到的字节必须与磁盘上那个文件完全一致。

        比字节而不是只比状态码：中间任何一层（FileResponse、测试客户端）
        若做了文本转码，ZIP 会坏掉，而状态码依然是 200——那种损坏只在
        用户真去解压时才暴露。
        """
        client, _ = _client(temp_data_dir)
        with client:
            result = _export(client)
            response = client.get(
                f"/api/exports/{result['archive_id']}/download", headers=_headers()
            )
            assert response.status_code == 200, response.text
            assert response.content == Path(result["path"]).read_bytes()
            assert len(response.content) == result["bytes"]

    def test_response_makes_the_browser_download_it(self, temp_data_dir: Path) -> None:
        """必须是 attachment，且带上真实文件名。

        少了 `Content-Disposition: attachment`，浏览器会尝试在标签页里渲染
        这坨二进制；少了 filename，存下来的文件名是 `download`，用户过几天
        根本认不出那是哪个项目的导出件。

        ## 为什么比的是**百分号编码后**的名字

        项目名是中文，文件名因此含非 ASCII 字符。HTTP 头只能放 ASCII，
        所以 Starlette 按 RFC 5987 输出 `filename*=utf-8''%E4%B8%8B...`。
        直接拿原始文件名去 `in` 判断永远不成立。
        这一条顺带钉住了「中文文件名能完整穿过下载链路」——那正是这个项目
        最常见的情形，一旦哪天被改成 latin-1 落字，用户存下来的就是乱码名。
        """
        from urllib.parse import quote

        client, _ = _client(temp_data_dir)
        with client:
            result = _export(client)
            response = client.get(
                f"/api/exports/{result['archive_id']}/download", headers=_headers()
            )
            disposition = response.headers["content-disposition"]
            assert "attachment" in disposition
            assert quote(Path(result["path"]).name) in disposition
            assert response.headers["content-type"] == "application/zip"

    def test_downloaded_bytes_are_a_readable_zip(self, temp_data_dir: Path) -> None:
        """下到的内容要真能当 ZIP 打开，并含 manifest。"""
        client, _ = _client(temp_data_dir)
        with client:
            result = _export(client)
            response = client.get(
                f"/api/exports/{result['archive_id']}/download", headers=_headers()
            )
            target = temp_data_dir / "downloaded.zip"
            target.write_bytes(response.content)
            with zipfile.ZipFile(target) as archive:
                assert "manifest.json" in archive.namelist()

    def test_download_does_not_consume_the_file(self, temp_data_dir: Path) -> None:
        """下载是纯读取：下完文件还在，能再下一次。

        GET 语义要求可重复。若哪天有人为了「省磁盘」在下载后删文件，
        用户第二次点下载就会 404，而第一次成功过——这种间歇性故障最难查。
        """
        client, _ = _client(temp_data_dir)
        with client:
            result = _export(client)
            url = f"/api/exports/{result['archive_id']}/download"
            assert client.get(url, headers=_headers()).status_code == 200
            assert Path(result["path"]).is_file()
            assert client.get(url, headers=_headers()).status_code == 200


class TestSecurity:
    def test_requires_launch_token(self, temp_data_dir: Path) -> None:
        """不带令牌不给下，令牌错也不给下。

        导出件是整个项目的全部数据。这个路由绝不能被加进 PUBLIC_PATHS。
        """
        client, _ = _client(temp_data_dir)
        with client:
            result = _export(client)
            url = f"/api/exports/{result['archive_id']}/download"
            assert client.get(url).status_code == 401
            assert client.get(url, headers={"X-Novel-OS-Token": "wrong"}).status_code == 403

    def test_path_traversal_attempts_are_rejected(self, temp_data_dir: Path) -> None:
        """穿越串在拼进 glob 之前就被格式校验判掉。

        逐个试而不是只试一个：`..` 与 `/` 是经典组合，而 `*` `?` 是
        glob 特有的——不卡通配符的话，一个 `*` 就能枚举导出目录之外的文件。
        """
        client, _ = _client(temp_data_dir)
        with client:
            for bad in [
                "../../../../windows/win.ini",
                "..%2f..%2fnovel_os.db",
                "*",
                "?" * 32,
                "a" * 31 + "/",
                "../secrets",
                "0123456789abcdef0123456789abcdeZ",  # 非十六进制
                "0123456789abcdef",  # 长度不足
            ]:
                response = client.get(f"/api/exports/{bad}/download", headers=_headers())
                # 400（格式不对）或 404（路由都没匹配上）都算挡住了；
                # 唯一不能出现的是 200 或 5xx。
                assert response.status_code in (400, 404), f"{bad} -> {response.status_code}"
                assert response.status_code != 200

    def test_symlink_out_of_exports_dir_is_refused(self, temp_data_dir: Path) -> None:
        """导出目录里指向外部的符号链接不给下。

        glob 会匹配到符号链接本身，`relative_to` 也会通过（链接文件确实在
        目录里）——所以必须先 `resolve()` 再比。这一条覆盖那道第二层保险。

        Windows 上建符号链接要管理员权限或开发者模式，建不了就跳过：
        跳过一条平台受限的断言，比用 `try/except` 把它变成永真断言好。
        """
        import pytest

        client, paths = _client(temp_data_dir)
        with client:
            outside = temp_data_dir / "outside-secret.zip"
            outside.write_bytes(b"PK\x03\x04 not really a project export")
            fake_id = "beefcafe" + "0" * 24
            link = paths.exports_dir / f"伪造-{fake_id[:8]}.novel-os-export.zip"
            paths.exports_dir.mkdir(parents=True, exist_ok=True)
            try:
                link.symlink_to(outside)
            except (OSError, NotImplementedError):
                pytest.skip("本机不允许创建符号链接（需要管理员权限或开发者模式）")

            response = client.get(f"/api/exports/{fake_id}/download", headers=_headers())
            assert response.status_code == 400, response.text
            assert "导出目录之外" in response.json()["detail"]["message"]


class TestErrorPaths:
    def test_unknown_archive_id_is_404_with_actionable_message(
        self, temp_data_dir: Path
    ) -> None:
        """格式对但查不到，要说清「可能被删了，重新导出即可」。

        导出目录是用户可以随手整理的，所以「文件没了」是正常情况而不是故障，
        文案不能只说「未找到」。
        """
        client, _ = _client(temp_data_dir)
        with client:
            response = client.get(
                f"/api/exports/{'a' * 32}/download", headers=_headers()
            )
            assert response.status_code == 404, response.text
            message = response.json()["detail"]["message"]
            assert "重新导出" in message

    def test_bad_archive_id_message_names_what_is_expected(
        self, temp_data_dir: Path
    ) -> None:
        """格式错误要告诉用户正确的形状，而不是只说「不合法」。"""
        client, _ = _client(temp_data_dir)
        with client:
            response = client.get("/api/exports/not-an-id/download", headers=_headers())
            assert response.status_code == 400, response.text
            assert "导出编号" in response.json()["detail"]["message"]

    def test_ambiguous_prefix_refuses_instead_of_guessing(
        self, temp_data_dir: Path
    ) -> None:
        """前缀撞车时报 409，绝不挑一个返回。

        挑错了用户拿到的是**另一个项目**的全部数据，而文件名看着还像对的，
        几乎不可能被发现。宁可让他去目录里自己取。
        """
        client, paths = _client(temp_data_dir)
        with client:
            result = _export(client)
            archive_id = result["archive_id"]
            # 造一个同前缀、不同项目名的文件，模拟 8 位前缀相撞。
            twin = paths.exports_dir / f"另一个项目-{archive_id[:8]}.novel-os-export.zip"
            twin.write_bytes(Path(result["path"]).read_bytes())

            response = client.get(
                f"/api/exports/{archive_id}/download", headers=_headers()
            )
            assert response.status_code == 409, response.text
            assert "多个文件" in response.json()["detail"]["message"]
