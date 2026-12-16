"""Tests for ssh-drop.

Run:  python3 -m unittest discover -s tests -v
"""
import importlib.machinery
import importlib.util
import os
import pty
import select
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "ssh-drop"


def load(name, rel):
    loader = importlib.machinery.SourceFileLoader(name, str(ROOT / rel))
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


sd = load("ssh_drop", "ssh-drop")
S, E = sd.PASTE_START, sd.PASTE_END


def tiny_png() -> bytes:
    import struct
    import zlib

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"\x00\xff\x00\x00")) + chunk(b"IEND", b""))


def set_pasteboard(name: str, js: str) -> None:
    """Fill a private named macOS pasteboard (never the user's clipboard)."""
    import subprocess
    subprocess.run(["osascript", "-l", "JavaScript", "-e",
                    f"ObjC.import('AppKit'); var pb = $.NSPasteboard.pasteboardWithName('{name}');"
                    f" pb.clearContents; {js}"], check=True, capture_output=True)


def release_pasteboard(name: str) -> None:
    import subprocess
    subprocess.run(["osascript", "-l", "JavaScript", "-e",
                    f"ObjC.import('AppKit'); $.NSPasteboard.pasteboardWithName('{name}').releaseGlobally"],
                   capture_output=True)


class Files(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="sdtest"))
        self.a = self.dir / "Screen Shot 1.png"
        self.a.write_bytes(b"png")
        self.b = self.dir / "b.txt"
        self.b.write_bytes(b"txt")


class LocalFiles(Files):
    def test_escaped_quoted_and_uri(self):
        esc = str(self.a).replace(" ", "\\ ")
        self.assertEqual(sd.local_files(esc), [self.a])
        self.assertEqual(sd.local_files(f"'{self.a}' {self.b} "), [self.a, self.b])
        self.assertEqual(sd.local_files("file://" + str(self.a).replace(" ", "%20")), [self.a])
        self.assertEqual(sd.local_files(f"{self.b}\n{esc}\n"), [self.b, self.a])

    def test_leaves_other_text_alone(self):
        for text in ["hello", f"look at {self.b}", "/nonexistent/x.png", str(self.dir),
                     "relative.png", "'unterminated", ""]:
            self.assertIsNone(sd.local_files(text), text)

    def test_hidden_and_big_files_refused(self):
        hidden = self.dir / ".secret"
        hidden.mkdir()
        (hidden / "key").write_bytes(b"k")
        self.assertIsNone(sd.local_files(str(hidden / "key")))
        big = self.dir / "big.bin"
        big.write_bytes(b"x")
        old, sd.MAX_BYTES = sd.MAX_BYTES, 0
        try:
            self.assertIsNone(sd.local_files(str(big)))
        finally:
            sd.MAX_BYTES = old


class Filter(Files):
    def make(self):
        self.uploaded = []

        def up(p):
            self.uploaded.append(p)
            return f"/home/u/sshed-file/drop-{len(self.uploaded)}{p.suffix}"
        return sd.PasteFilter(lambda t: sd.rewrite(t, up))

    def test_bracketed_split_at_every_byte(self):
        data = b"x" + S + str(self.b).encode() + b" " + E + b"y"
        want = b"x" + S + b"/home/u/sshed-file/drop-1.txt " + E + b"y"
        for cut in range(1, len(data)):
            f = self.make()
            out = f.feed(data[:cut]) + f.feed(data[cut:])
            self.assertEqual(out, want, cut)
            self.assertFalse(f.pending())

    def test_plain_paste_without_brackets(self):
        f = self.make()
        self.assertEqual(f.feed(str(self.b).encode()), b"/home/u/sshed-file/drop-1.txt")

    def test_keystrokes_and_text_untouched(self):
        f = self.make()
        for chunk in [b"/", b"\x1b[A", b"hello", S + b"some text" + E]:
            self.assertEqual(f.feed(chunk), chunk)
        self.assertEqual(self.uploaded, [])

    def test_lone_escape_held_then_flushed(self):
        f = self.make()
        self.assertEqual(f.feed(b"\x1b"), b"")
        self.assertTrue(f.pending())
        self.assertEqual(f.flush(), b"\x1b")

    def test_failed_upload_keeps_paste(self):
        def boom(_):
            raise RuntimeError
        f = sd.PasteFilter(lambda t: sd.rewrite(t, boom))
        chunk = S + str(self.b).encode() + E
        self.assertEqual(f.feed(chunk), chunk)

    def test_unfinished_paste_flushes(self):
        f = self.make()
        self.assertEqual(f.feed(S + b"abc"), b"")
        self.assertTrue(f.pending())
        self.assertEqual(f.flush(), S + b"abc")


class Args(unittest.TestCase):
    def test_destination(self):
        cases = {("vm",): 0, ("-p", "22", "u@vm"): 2, ("-p22", "vm", "ls"): 1,
                 ("-vt", "-o", "A=b", "vm"): 3, ("-i", "k", "--", "vm"): 3, ("-v",): None,
                 ("-o", "-N", "vm"): 2}
        for args, want in cases.items():
            self.assertEqual(sd.parse_ssh_args(list(args))[0], want, args)

    def test_only_interactive_sessions_are_wrapped(self):
        yes = [["vm"], ["-p", "22", "u@vm"], ["-t", "vm", "tmux", "attach"], ["-tt", "vm", "top"],
               ["-o", "N=1", "vm"], ["-L", "8080:localhost:80", "vm"]]
        no = [["vm", "ls"], ["-N", "-L", "8080:x:80", "vm"], ["-T", "vm"], ["-fN", "vm"],
              ["-O", "check", "vm"], ["-V"], ["-G", "vm"], ["-W", "h:22", "jump"]]
        for args in yes:
            self.assertTrue(sd.wants_proxy(args, True, True), args)
        for args in no:
            self.assertFalse(sd.wants_proxy(args, True, True), args)
        self.assertFalse(sd.wants_proxy(["vm"], True, False))  # output redirected
        self.assertFalse(sd.wants_proxy(["vm"], False, True))  # input piped


class CtrlV(Files):
    def make(self, result, bracketed=True):
        self.calls = 0

        def clip():
            self.calls += 1
            return result
        return sd.PasteFilter(lambda t: None, clip, lambda: bracketed)

    def test_ctrl_v_pastes_uploaded_clipboard(self):
        f = self.make("/srv/drop-1.png ")
        self.assertEqual(f.feed(b"\x16"), S + b"/srv/drop-1.png " + E)
        self.assertEqual(f.feed(b"a\x16b"), b"a" + S + b"/srv/drop-1.png " + E + b"b")

    def test_without_bracketed_paste_sends_plain_text(self):
        f = self.make("/srv/drop-1.png ", bracketed=False)
        self.assertEqual(f.feed(b"\x16"), b"/srv/drop-1.png ")

    def test_kitty_keyboard_ctrl_v(self):
        f = self.make("/srv/x.png ")
        for key in (b"\x1b[118;5u", b"\x1b[118;5:1u"):
            self.assertEqual(f.feed(key), S + b"/srv/x.png " + E)

    def test_nothing_on_clipboard_passes_ctrl_v_through(self):
        f = self.make(None)
        self.assertEqual(f.feed(b"\x16"), b"\x16")
        self.assertEqual(f.feed(b"\x1b[118;5u"), b"\x1b[118;5u")
        self.assertEqual(self.calls, 2)

    def test_clipboard_only_read_on_ctrl_v(self):
        f = self.make("/srv/x.png ")
        for chunk in [b"v", b"hello", S + b"text" + E, b"\x1b[A", str(self.b).encode()]:
            f.feed(chunk)
        self.assertEqual(self.calls, 0)

    def test_empty_paste_reads_clipboard(self):
        f = self.make("/srv/x.png ")
        self.assertEqual(f.feed(S + E), S + b"/srv/x.png " + E)

    def test_off_means_untouched(self):
        f = sd.PasteFilter(lambda t: None)
        self.assertEqual(f.feed(b"\x16"), b"\x16")


class ClipboardPaste(Files):
    def test_image_uploaded_and_temp_removed(self):
        tmp = tempfile.mkdtemp(prefix="sdclip")
        img = Path(tmp) / "clipboard-1.png"

        def read(_):
            img.write_bytes(b"png")
            return [img]
        got = sd.clipboard_paste(lambda p: "/srv/" + p.name, tmp, read)
        self.assertEqual(got, "/srv/clipboard-1.png ")
        self.assertFalse(img.exists())

    def test_copied_files_kept(self):
        tmp = tempfile.mkdtemp(prefix="sdclip")
        got = sd.clipboard_paste(lambda p: "/srv/" + p.name.replace(" ", "_"), tmp,
                                 lambda _: [self.a, self.b])
        self.assertEqual(got, "/srv/Screen_Shot_1.png /srv/b.txt ")
        self.assertTrue(self.a.exists() and self.b.exists())

    def test_refusals(self):
        hidden = self.dir / ".secret"
        hidden.mkdir()
        (hidden / "k").write_bytes(b"k")
        for files in ([], [self.dir], [hidden / "k"], [self.b, hidden / "k"]):
            self.assertIsNone(sd.clipboard_paste(lambda p: "/srv/x", "/nonexistent", lambda _: files))

    def test_failed_upload(self):
        def boom(_):
            raise RuntimeError
        self.assertIsNone(sd.clipboard_paste(boom, "/nonexistent", lambda _: [self.b]))


class Mode(unittest.TestCase):
    def test_tracks_bracketed_paste_across_reads(self):
        m = sd.BracketedPasteMode()
        self.assertFalse(m.on)
        m.feed(b"hello\x1b[?20")
        m.feed(b"04h world")
        self.assertTrue(m.on)
        m.feed(b"\x1b[?1004;2004l")
        self.assertFalse(m.on)
        m.feed(b"\x1b[?1049h")
        self.assertFalse(m.on)


@unittest.skipUnless(sys.platform == "darwin", "macOS pasteboard")
class MacPasteboard(Files):
    def setUp(self):
        super().setUp()
        self.board = f"ssh-drop-test-{os.getpid()}"
        os.environ["SSH_DROP_PASTEBOARD"] = self.board
        self.png = self.dir / "shot.png"
        self.png.write_bytes(tiny_png())

    def tearDown(self):
        os.environ.pop("SSH_DROP_PASTEBOARD", None)
        release_pasteboard(self.board)

    def test_image(self):
        set_pasteboard(self.board, f"pb.setDataForType($.NSData.dataWithContentsOfFile('{self.png}'),"
                                   " $.NSPasteboardTypePNG)")
        tmp = tempfile.mkdtemp(prefix="sdclip")
        got = sd.read_clipboard(tmp)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0].read_bytes()[:8], b"\x89PNG\r\n\x1a\n")

    def test_copied_files(self):
        set_pasteboard(self.board, f"pb.writeObjects($([$.NSURL.fileURLWithPath('{self.png}'),"
                                   f" $.NSURL.fileURLWithPath('{self.b}')]))")
        self.assertEqual(sd.read_clipboard(tempfile.mkdtemp()), [self.png, self.b])

    def test_text_is_not_a_file(self):
        set_pasteboard(self.board, "pb.setStringForType('hello', $.NSPasteboardTypeString)")
        self.assertEqual(sd.read_clipboard(tempfile.mkdtemp()), [])


FAKE_SSH = textwrap.dedent("""\
    #!/usr/bin/env python3
    # Upload calls (-S) run their command with HOME=$FAKE_HOME; the session logs its input.
    import os, sys
    a = sys.argv[1:]
    if "-S" in a:
        os.environ["HOME"] = os.environ["FAKE_HOME"]
        os.execvp("sh", ["sh", "-c", a[-1]])
    import tty; tty.setraw(0)
    with open(os.environ["FAKE_LOG"], "ab", buffering=0) as log:
        while True:
            d = os.read(0, 4096)
            if not d or b"QUIT" in d:
                break
            log.write(d)
""")


class EndToEnd(Files):
    def session(self, keys: bytes, env_extra=None) -> tuple[bytes, Path]:
        """Run ssh-drop with a stand-in ssh, type `keys`, return what reached the server."""
        fake = self.dir / "fake-ssh"
        fake.write_text(FAKE_SSH)
        fake.chmod(0o755)
        home, log = self.dir / "remote-home", self.dir / "log"
        home.mkdir()
        env = dict(os.environ, SSH_DROP_BIN=str(fake), FAKE_HOME=str(home), FAKE_LOG=str(log),
                   **(env_extra or {}))
        pid, fd = pty.fork()
        if pid == 0:
            os.execve(sys.executable, [sys.executable, str(SCRIPT), "vm"], env)
        try:
            time.sleep(0.5)
            os.write(fd, keys + b"END")
            deadline = time.time() + 10
            while time.time() < deadline and not (log.exists() and log.read_bytes().endswith(b"END")):
                time.sleep(0.1)
            os.write(fd, b"QUIT")
            while select.select([fd], [], [], 2)[0]:
                try:
                    if not os.read(fd, 4096):
                        break
                except OSError:
                    break
        finally:
            os.waitpid(pid, 0)
        return log.read_bytes()[:-3], home / "sshed-file"

    def test_drop_uploads_and_pastes_server_path(self):
        got, saved_dir = self.session(S + str(self.a).replace(" ", "\\ ").encode() + b" " + E)
        saved = list(saved_dir.iterdir())
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0].read_bytes(), b"png")
        self.assertEqual(saved[0].suffix, ".png")
        self.assertEqual(saved[0].stat().st_mode & 0o777, 0o600)
        self.assertEqual(got, S + str(saved[0]).encode() + b" " + E)

    @unittest.skipUnless(sys.platform == "darwin", "macOS pasteboard")
    def test_ctrl_v_uploads_clipboard_image(self):
        board = f"ssh-drop-test-e2e-{os.getpid()}"
        png = self.dir / "shot.png"
        png.write_bytes(tiny_png())
        set_pasteboard(board, f"pb.setDataForType($.NSData.dataWithContentsOfFile('{png}'),"
                              " $.NSPasteboardTypePNG)")
        try:
            got, saved_dir = self.session(b"\x16", {"SSH_DROP_PASTEBOARD": board})
        finally:
            release_pasteboard(board)
        saved = list(saved_dir.iterdir())
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0].read_bytes(), png.read_bytes())
        self.assertEqual(got, str(saved[0]).encode() + b" ")  # stand-in server never asked for paste marks

if __name__ == "__main__":
    unittest.main()
