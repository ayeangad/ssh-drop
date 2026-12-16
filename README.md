# ssh-drop

Drag files from your laptop into a remote `ssh` session, in any terminal.

You're ssh'd into a server, running something like [Claude Code](https://docs.claude.com/en/docs/claude-code). You drag a screenshot onto the terminal window, and it attaches on the server, exactly as it would locally.

```
$ ssh my-vm
my-vm$ claude
> [drag Screenshot.png onto the window]
> [Image #1] what's wrong with this layout?
```

- **Any terminal** that types a dropped file's path, which common terminals do (Ghostty, Terminal.app, iTerm2, kitty, WezTerm, Alacritty), inside tmux or not.
- **Nothing to install on the server.** It needs only `sh`, `mkdir` and `cat`, which every Linux and macOS server has.
- **No second login.** Files travel over the ssh connection you already have open.
- **One Python file on your laptop**, standard library only.

## The problem

When you drop a file onto a terminal, the terminal types the file's path, e.g. `/Users/you/Desktop/Screenshot.png`. That path exists on your laptop, but the program reading it is on the server, so it can't open the file. Pasting an image with Ctrl+V doesn't help either: the server reads its own clipboard, not yours.

## Install

On your **laptop** (the machine you run `ssh` from), on macOS or Linux with Python 3.9 or newer:

```bash
git clone https://github.com/ayeangad/ssh-drop.git ~/ssh-drop && ~/ssh-drop/install.sh
```

Or as a one-liner without a clone:

```bash
curl -fsSL https://raw.githubusercontent.com/ayeangad/ssh-drop/main/install.sh | bash
```

The installer:

1. copies `ssh-drop` to `~/.local/bin`, which you can change with `SSH_DROP_PREFIX=/some/dir`, and
2. adds `alias ssh=ssh-drop` to your `~/.zshrc` and/or `~/.bashrc`, so you keep typing `ssh`.

Then **open a new terminal tab** so the alias takes effect. If the installer says `~/.local/bin` isn't on your `PATH`, add this to your shell rc file:

```bash
export PATH="$HOME/.local/bin:$PATH"
```

If you'd rather not alias `ssh`, use `./install.sh --no-alias` and type `ssh-drop my-vm` when you want it.

## Use

```bash
ssh my-vm          # connect as usual; every ssh option works
```

On the server, start whatever you're working in (`claude`, a shell, an editor) and drag files onto the terminal window. The files are copied to `~/sshed-file/` on the server, and their server paths are pasted in place of the local ones:

```
/home/you/sshed-file/drop-20261216-143012-4242-1.png
```

You can drop several files at once.

To try it without Claude Code, drop a file at the server's shell prompt and run `ls -l` on the path that appears.

## How it works

```
 Laptop                                                 Server
 ┌──────────────────────────────────────┐   ssh       ┌───────────────────────────┐
 │ terminal ──▶ ssh-drop ──▶ ssh ═══════╪═════════════╪══▶ your session (claude…) │
 │                 │                    │             │                           │
 │   paste is a local file path?        │             │                           │
 │                 └──▶ upload over the │  same       │                           │
 │                      control socket ═╪═ connection═╪══▶ ~/sshed-file/drop-….png│
 │                 paste the server path│             │                           │
 └──────────────────────────────────────┘             └───────────────────────────┘
```

1. `ssh-drop` starts the real `ssh` inside a pseudo-terminal, with an ssh control socket (`ControlMaster`) in a private temporary folder. Everything you type passes through unchanged.
2. It watches your input for pastes. Terminals mark pastes with *bracketed paste*. A whole path arriving at once, without those marks, also counts: keystrokes arrive one at a time.
3. If a paste is **nothing but paths to existing local files**, it uploads each file through the control socket into `~/sshed-file/` on the server. Because the socket reuses your open connection, there's no password prompt and no second login.
4. It pastes the server paths in place of the local ones. If an upload fails, the original paste goes through instead, so nothing is ever lost.

It never touches anything else: ordinary text, keystrokes, and pastes that mix text and paths are all passed through unchanged.

## When it steps aside

`ssh-drop` only wraps interactive sessions. In all these cases it runs plain `ssh` with no wrapper at all, so scripts, pipes and port forwards behave exactly as before:

- running a remote command without `-t`: `ssh my-vm ls`, `ssh my-vm 'cat log' > log`
- piped or redirected input or output: `echo hi | ssh my-vm`, `ssh my-vm > out`
- `-N`, `-T`, `-f`, `-W`, `-O`, `-G`, `-V`, `-Q`
- `SSH_DROP=off` is set

Tools that call `ssh` themselves (`git`, `scp`, `rsync`, VS Code Remote) never see the alias, because aliases only apply to commands you type in your shell.

To skip it once: `command ssh my-vm` or `SSH_DROP=off ssh my-vm`.

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `SSH_DROP` | `auto` | `off` makes `ssh-drop` run plain `ssh` |
| `SSH_DROP_REMOTE_DIR` | `sshed-file` | folder on the server, relative to your home folder there |
| `SSH_DROP_MAX_MB` | `50` | larger files are left as a plain path |
| `SSH_DROP_BIN` | `ssh` | the ssh binary to run |

## Security

- **Your laptop decides what gets sent; the server can't ask for anything.** Uploads only happen when *you* paste or drop paths to local files.
- **Hidden files are never uploaded.** If any part of the path starts with a dot (e.g. `~/.ssh/id_ed25519`, `~/.aws/credentials`), the paste is left as plain text.
- **Folders are never uploaded, and neither are files over `SSH_DROP_MAX_MB`.**
- Files on the server get a generated name (`drop-<time>-<pid>-<n>.<ext>`). The original filename is never used, only its extension, and only if it's plain alphanumeric.
- Uploaded files are created `0600` in a `0700` folder.
- The control socket sits in a private (`0700`) temporary folder and is removed when the session ends.

Remember that pasting a path to a regular local file uploads that file. That's the point, but keep it in mind before pasting paths to files that shouldn't leave your laptop. Use `command ssh` for those sessions.

## Troubleshooting

**A drop still shows a `/Users/...` path on the server.**
- Is the alias active? `type ssh` should say `ssh is an alias for ssh-drop`. If it doesn't, open a new tab or `source ~/.zshrc`.
- Did you start ssh with a remote command, e.g. `ssh my-vm tmux attach`? Add `-t` (`ssh -t my-vm tmux attach`), which you need for that anyway.
- Is the file hidden, a folder, or over 50 MB? Those are left as paths on purpose.
- Can the server write to `~/sshed-file`? Run `SSH_DROP=off ssh my-vm 'mkdir -p ~/sshed-file && echo ok'` to check.

**Pressing Escape feels slightly delayed.** A lone Escape is held for 50 ms in case it starts a paste marker, so this should be barely noticeable. If it bothers you, open an issue.

## Limitations

- macOS and Linux laptops only. On Windows, use WSL.
- The server needs a POSIX `sh` (any Linux, macOS or BSD server). On a Windows OpenSSH server, the upload fails and the plain path is pasted.
- `mosh` isn't supported, only `ssh`.
- Drops are recognised by their pasted paths, so a terminal that drops something other than paths (e.g. image data) won't trigger an upload.

## Uninstall

```bash
~/ssh-drop/install.sh --uninstall
```

or, if you used the one-liner:

```bash
curl -fsSL https://raw.githubusercontent.com/ayeangad/ssh-drop/main/install.sh | bash -s -- --uninstall
```

This removes `~/.local/bin/ssh-drop` and the alias lines. Files already uploaded to servers stay in `~/sshed-file/` there.

## Development

```bash
python3 -m unittest discover -s tests -v
```

The tests cover recognising paths (escaped, quoted, `file://`, several files), leaving other input alone, paste markers split at every byte, hidden and oversized files, failed uploads, ssh argument parsing, when to step aside, and a full end-to-end run through a pseudo-terminal with a stand-in `ssh`. CI runs them on macOS and Linux.

## License

MIT, see [LICENSE](LICENSE).
