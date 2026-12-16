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
    def test_drop_uploads_and_pastes_server_path(self):
        fake = self.dir / "fake-ssh"
        fake.write_text(FAKE_SSH)
        fake.chmod(0o755)
        home, log = self.dir / "remote-home", self.dir / "log"
        home.mkdir()
        env = dict(os.environ, SSH_DROP_BIN=str(fake), FAKE_HOME=str(home), FAKE_LOG=str(log))

        pid, fd = pty.fork()
        if pid == 0:
            os.execve(sys.executable, [sys.executable, str(SCRIPT), "vm"], env)
        try:
            time.sleep(0.5)
            os.write(fd, S + str(self.a).replace(" ", "\\ ").encode() + b" " + E)
            deadline = time.time() + 10
            while time.time() < deadline and not (log.exists() and E in log.read_bytes()):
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

        got = log.read_bytes()
        saved = list((home / "sshed-file").iterdir())
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0].read_bytes(), b"png")
        self.assertEqual(saved[0].suffix, ".png")
        self.assertEqual(saved[0].stat().st_mode & 0o777, 0o600)
        self.assertEqual(got, S + str(saved[0]).encode() + b" " + E)


if __name__ == "__main__":
    unittest.main()
