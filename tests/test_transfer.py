import io
import re
import socket
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import Mock, patch

import localtransport as lt


class TransferTests(unittest.TestCase):
    def test_terminal_progress_finishes_between_periodic_updates(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "movie.mkv"
            path.write_bytes(b"x" * 200)
            sock = Mock()
            sock.sendfile.side_effect = [199, 1]
            log = io.StringIO()
            with redirect_stderr(log), patch.object(log, "isatty", return_value=True), \
                    patch.object(lt.time, "monotonic", side_effect=[0, 1, 1.1, 1.2]):
                lt.send_file(sock, path, 200, memoryview(bytearray(199)))
            self.assertEqual(re.findall(r"(\d+)%", log.getvalue()), ["0", "99", "100"])
            self.assertTrue(log.getvalue().endswith("\n"))

    def test_empty_and_fast_files_print_one_completion_each(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "subtitle.srt"
            log = io.StringIO()
            with redirect_stderr(log):
                for content in (b"", b"subtitles"):
                    path.write_bytes(content)
                    sock = Mock()
                    sock.sendfile.return_value = len(content)
                    lt.send_file(sock, path, len(content), memoryview(bytearray(32)))
            self.assertEqual(re.findall(r"(\d+)%", log.getvalue()), ["100", "100"])
            self.assertNotIn("\r", log.getvalue())

    def test_finished_file_is_readable_during_transfer_and_survives_disconnect(self):
        with tempfile.TemporaryDirectory() as temp, ThreadPoolExecutor(1) as pool:
            output = Path(temp).resolve()
            album = output / "电影"
            first = album / "字幕.srt"
            second = album / "正片.mkv"
            client, server = socket.socketpair()
            with server, client, client.makefile("rb") as replies:
                client.settimeout(5)
                server.settimeout(5)
                receiving = pool.submit(lt.receive_one, server, output)
                lt.write_message(client, {"app": lt.PROTOCOL, "name": album.name})
                lt.await_ok(replies)
                lt.write_message(client, {"path": album.name, "size": None})
                subtitle = "中文字幕".encode()
                lt.write_message(client, {"path": "电影/字幕.srt", "size": len(subtitle)})
                client.sendall(subtitle)
                lt.write_message(client, {"path": "电影/正片.mkv", "size": 2 * lt.MIB})
                client.sendall(b"x" * lt.MIB)

                deadline = time.monotonic() + 5
                while not second.exists() or second.stat().st_size < lt.MIB:
                    if receiving.done():
                        receiving.result()
                    if time.monotonic() >= deadline:
                        self.fail("the active file never appeared under its final name")
                    time.sleep(0.01)
                self.assertEqual(first.read_bytes(), subtitle)
                self.assertEqual(list(output.iterdir()), [album])
                client.shutdown(socket.SHUT_WR)
                with self.assertRaises(EOFError):
                    receiving.result(timeout=5)
                self.assertEqual(first.read_bytes(), subtitle)
                self.assertFalse(second.exists())
