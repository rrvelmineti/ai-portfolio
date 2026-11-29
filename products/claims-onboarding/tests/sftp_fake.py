"""A small in-process SFTP server for tests: a real SSH handshake with its own host key,
serving a temporary folder. It records what clients do (connections, password attempts) so
tests can prove, for example, that no password is sent to a server with the wrong host key."""

from __future__ import annotations

import contextlib
import os
import socket
import stat
import threading
from pathlib import Path
from typing import Any

import paramiko
from paramiko import SFTPAttributes, SFTPHandle, SFTPServer, SFTPServerInterface

# numeric protocol codes (types-paramiko doesn't export them at module level)
SFTP_OK, SFTP_PERMISSION_DENIED = 0, 3
AUTH_SUCCESSFUL, AUTH_FAILED = 0, 1
OPEN_SUCCEEDED, OPEN_FAILED_PROHIBITED = 0, 1


class _Handle(SFTPHandle):
    readfile: Any
    writefile: Any
    filename: str

    def stat(self) -> SFTPAttributes | int:
        try:
            return SFTPAttributes.from_stat(os.fstat(self.readfile.fileno()))
        except OSError as exc:
            return SFTPServer.convert_errno(exc.errno or 0)

    def chattr(self, attr: SFTPAttributes) -> int:
        return SFTP_OK


class FakeSftp(SFTPServerInterface):
    """The SFTP side: files under ``root``; ``deny_moves`` refuses rename and mkdir;
    ``extra_entries`` are listed in ``root`` too (for names a real file system can't hold)."""

    def __init__(self, server: Any, *args: Any, **kwargs: Any) -> None:  # noqa: ANN401
        super().__init__(server, *args, **kwargs)
        self.root: Path = server.root
        self.deny_moves: bool = server.deny_moves
        self.extra_entries: list[SFTPAttributes] = server.extra_entries

    def _real(self, path: str) -> Path:
        target = (self.root / path.lstrip("/")).resolve()
        if self.root.resolve() not in (target, *target.parents):
            raise PermissionError(path)  # the jail: nothing outside the served folder
        return target

    def list_folder(self, path: str) -> list[SFTPAttributes] | int:
        try:
            real = self._real(path)
            out = []
            for name in sorted(os.listdir(real)):
                attr = SFTPAttributes.from_stat(os.lstat(real / name), name)
                out.append(attr)
        except OSError as exc:
            return SFTPServer.convert_errno(exc.errno or 0)
        if self.extra_entries and path.rstrip("/").endswith("inbox"):
            out.extend(self.extra_entries)
        return out

    def stat(self, path: str) -> SFTPAttributes | int:
        try:
            return SFTPAttributes.from_stat(os.stat(self._real(path)))
        except OSError as exc:
            return SFTPServer.convert_errno(exc.errno or 0)

    def lstat(self, path: str) -> SFTPAttributes | int:
        try:
            return SFTPAttributes.from_stat(os.lstat(self._real(path)))
        except OSError as exc:
            return SFTPServer.convert_errno(exc.errno or 0)

    def open(self, path: str, flags: int, attr: SFTPAttributes) -> SFTPHandle | int:
        try:
            real = self._real(path)
            fd = os.open(real, flags | getattr(os, "O_BINARY", 0), 0o644)
        except OSError as exc:
            return SFTPServer.convert_errno(exc.errno or 0)
        mode = "wb" if flags & (os.O_WRONLY | os.O_RDWR) else "rb"
        handle = _Handle(flags)
        handle.filename = str(real)
        handle.readfile = handle.writefile = os.fdopen(fd, mode)
        return handle

    def remove(self, path: str) -> int:
        try:
            os.remove(self._real(path))
        except OSError as exc:
            return SFTPServer.convert_errno(exc.errno or 0)
        return SFTP_OK

    def rename(self, oldpath: str, newpath: str) -> int:
        if self.deny_moves:
            return SFTP_PERMISSION_DENIED
        try:
            os.rename(self._real(oldpath), self._real(newpath))
        except OSError as exc:
            return SFTPServer.convert_errno(exc.errno or 0)
        return SFTP_OK

    def posix_rename(self, oldpath: str, newpath: str) -> int:
        return self.rename(oldpath, newpath)

    def mkdir(self, path: str, attr: SFTPAttributes) -> int:
        if self.deny_moves:
            return SFTP_PERMISSION_DENIED
        try:
            os.mkdir(self._real(path))
        except OSError as exc:
            return SFTPServer.convert_errno(exc.errno or 0)
        return SFTP_OK

    def chattr(self, path: str, attr: SFTPAttributes) -> int:
        try:
            if attr.st_mtime is not None and attr.st_atime is not None:
                os.utime(self._real(path), (attr.st_atime, attr.st_mtime))
        except OSError as exc:
            return SFTPServer.convert_errno(exc.errno or 0)
        return SFTP_OK

    def canonicalize(self, path: str) -> str:
        return "/" + os.path.normpath(path).lstrip("/") if path not in ("", ".") else "/"


class _Auth(paramiko.ServerInterface):
    def __init__(self, owner: FakeSftpServer) -> None:
        self.owner = owner
        # read by FakeSftp (paramiko hands it this object as ``server``)
        self.root: Path = owner.root
        self.deny_moves: bool = owner.deny_moves
        self.extra_entries: list[SFTPAttributes] = owner.extra_entries

    def get_allowed_auths(self, username: str) -> str:
        return "password,publickey"

    def check_auth_password(self, username: str, password: str) -> int:
        self.owner.password_attempts += 1
        ok = username == self.owner.username and password == self.owner.password
        return AUTH_SUCCESSFUL if ok else AUTH_FAILED

    def check_auth_publickey(self, username: str, key: paramiko.PKey) -> int:
        self.owner.key_attempts += 1
        ok = username == self.owner.username and key == self.owner.authorized_key
        return AUTH_SUCCESSFUL if ok else AUTH_FAILED

    def check_channel_request(self, kind: str, chanid: int) -> int:
        return OPEN_SUCCEEDED if kind == "session" else OPEN_FAILED_PROHIBITED


class FakeSftpServer:
    """``with FakeSftpServer(tmp_path) as server:`` then connect to ``127.0.0.1:server.port``.
    The served folder is ``server.root``; the pinned key line is ``server.host_key_line``."""

    def __init__(self, root: Path, *, username: str = "client",
                 password: str = "pw-for-tests",  # noqa: S107 - test server only

                 host_key: paramiko.PKey | None = None, deny_moves: bool = False,
                 drop_first: int = 0, silent: bool = False,
                 authorized_key: paramiko.PKey | None = None) -> None:  # fmt: skip
        self.root = root
        self.username, self.password = username, password
        self.host_key = host_key or paramiko.ECDSAKey.generate()
        self.authorized_key = authorized_key
        self.deny_moves = deny_moves
        self.drop_first = drop_first  # close this many connections at once (transient errors)
        self.silent = silent  # accept, then say nothing (a timeout)
        self.extra_entries: list[SFTPAttributes] = []
        self.connections = 0
        self.password_attempts = 0
        self.key_attempts = 0
        self._sock = socket.socket()
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(8)
        self.port: int = self._sock.getsockname()[1]
        self._stop = False
        self._threads: list[threading.Thread] = []

    @property
    def host_key_line(self) -> str:
        return key_line(self.host_key)

    def __enter__(self) -> FakeSftpServer:
        thread = threading.Thread(target=self._accept_loop, daemon=True)
        thread.start()
        self._threads.append(thread)
        return self

    def __exit__(self, *_exc: object) -> None:
        self._stop = True
        with contextlib.suppress(OSError):
            socket.create_connection(("127.0.0.1", self.port), timeout=1).close()
        self._sock.close()

    def _accept_loop(self) -> None:
        while not self._stop:
            try:
                conn, _ = self._sock.accept()
            except OSError:
                return
            self.connections += 1
            if self._stop:
                conn.close()
                return
            if self.drop_first > 0:
                self.drop_first -= 1
                conn.close()
                continue
            if self.silent:
                self._threads.append(threading.Thread(target=self._hold, args=(conn,), daemon=True))
                self._threads[-1].start()
                continue
            thread = threading.Thread(target=self._serve, args=(conn,), daemon=True)
            thread.start()
            self._threads.append(thread)

    def _hold(self, conn: socket.socket) -> None:
        threading.Event().wait(5)
        conn.close()

    def _serve(self, conn: socket.socket) -> None:
        transport = paramiko.Transport(conn)
        transport.add_server_key(self.host_key)
        transport.set_subsystem_handler("sftp", SFTPServer, sftp_si=FakeSftp)
        auth = _Auth(self)
        try:
            transport.start_server(server=auth)
            channel = transport.accept(30)  # keep it referenced: a collected channel is closed
            while channel is not None and transport.is_active() and not self._stop:
                threading.Event().wait(0.05)
        except (paramiko.SSHException, EOFError, OSError):
            pass
        finally:
            transport.close()


def regular(name: str, size: int = 10, mtime: int = 1_700_000_000) -> SFTPAttributes:
    """A listing entry for a regular file that doesn't exist on disk (for odd names)."""
    attr = SFTPAttributes()
    attr.filename, attr.st_size, attr.st_mtime = name, size, mtime
    attr.st_mode = stat.S_IFREG | 0o644
    return attr


def key_line(key: paramiko.PKey) -> str:
    """``ssh-keyscan``-style public key line."""
    import base64

    return f"{key.get_name()} {base64.b64encode(key.asbytes()).decode()}"
