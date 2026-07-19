from __future__ import annotations

import json
import secrets
import tempfile
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


class ClientError(RuntimeError):
    pass


class ApiClient:
    def __init__(self, base_url: str, profile_path: str | Path):
        self.base_url = base_url.rstrip("/") + "/api/v1"
        self.profile_path = Path(profile_path)
        self.profile = json.loads(self.profile_path.read_text()) if self.profile_path.exists() else {}

    def save_tokens(self, tokens: dict) -> None:
        self.profile.update({key: tokens[key] for key in ("access_token", "refresh_token")})
        self.profile_path.write_text(json.dumps(self.profile, indent=2), encoding="utf-8")

    def request(self, method: str, path: str, body=None, headers=None, query=None, retry=True):
        url = self.base_url + path + (("?" + urlencode(query)) if query else "")
        request_headers = {"Accept": "application/json", **(headers or {})}
        if self.profile.get("access_token"):
            request_headers["Authorization"] = "Bearer " + self.profile["access_token"]
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            request_headers["Content-Type"] = "application/json"
        try:
            with urlopen(Request(url, data=data, headers=request_headers, method=method), timeout=15) as response:
                payload = json.loads(response.read() or b"null")
                return payload, dict(response.headers)
        except HTTPError as error:
            if error.code == 401 and retry and self.profile.get("refresh_token"):
                self.refresh()
                return self.request(method, path, body, headers, query, False)
            raw = error.read()
            try:
                detail = json.loads(raw)["error"]
                raise ClientError(f"{error.code} {detail['code']}: {detail['message']}") from None
            except (ValueError, KeyError):
                raise ClientError(f"HTTP {error.code}: {raw.decode(errors='replace')}") from None

    def refresh(self) -> None:
        token = self.profile.get("refresh_token")
        if not token:
            raise ClientError("Login is required")
        old = self.profile
        self.profile = {}
        try:
            payload, _ = self.request("POST", "/auth/refresh", {"refresh_token": token}, retry=False)
        finally:
            self.profile = old
        self.save_tokens(payload)

    def upload_files(self, path: str, files: list[Path], fields: dict[str, str], retry=True):
        boundary = "web-radio-" + secrets.token_hex(16)
        with tempfile.TemporaryFile() as body:
            for name, value in fields.items():
                body.write(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{value}\r\n".encode())
            for file_path in files:
                body.write(f"--{boundary}\r\nContent-Disposition: form-data; name=\"files\"; filename=\"{file_path.name}\"\r\nContent-Type: application/octet-stream\r\n\r\n".encode())
                with file_path.open("rb") as source:
                    for chunk in iter(lambda: source.read(1024 * 1024), b""):
                        body.write(chunk)
                body.write(b"\r\n")
            body.write(f"--{boundary}--\r\n".encode())
            size = body.tell()
            body.seek(0)
            headers = {"Accept": "application/json", "Content-Type": f"multipart/form-data; boundary={boundary}",
                       "Content-Length": str(size)}
            if self.profile.get("access_token"):
                headers["Authorization"] = "Bearer " + self.profile["access_token"]
            try:
                with urlopen(Request(self.base_url + path, data=body, headers=headers, method="POST"), timeout=3600) as response:
                    return json.loads(response.read()), dict(response.headers)
            except HTTPError as error:
                if error.code == 401 and retry and self.profile.get("refresh_token"):
                    self.refresh()
                    return self.upload_files(path, files, fields, False)
                raw = error.read()
                try:
                    detail = json.loads(raw)["error"]
                    raise ClientError(f"{error.code} {detail['code']}: {detail['message']}") from None
                except (ValueError, KeyError):
                    raise ClientError(f"HTTP {error.code}: {raw.decode(errors='replace')}") from None
