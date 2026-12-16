# Desktop spike

The spike behind [`design/details/disposable-desktops.md`](../../design/details/disposable-desktops.md) (#1155). It checks that a model can operate a sandboxed Linux desktop through a handful of tools, before the real feature is built.

## What it does

`drive.py`:
1. builds `image/`: Debian with a virtual screen (Xvfb), a window manager, the Mousepad text editor, `xdotool` for input, ImageMagick for screenshots, and the accessibility bus;
2. starts a desktop with no network, all capabilities dropped and a non-root user;
3. gives the model six tools (`screenshot`, `elements`, `click`, `type`, `key`, `read_file`) and asks it to write a line and save it through the editor's Save dialog;
4. removes the container, whatever happens.

The tools are plain `docker exec` calls. In the real feature they're a bundled MCP server, governed and audited.

## Run it

Needs docker and an OpenRouter key. It costs about $0.05 on Kimi K3.

```bash
uv run python examples/desktop-spike/drive.py                        # openrouter, moonshotai/kimi-k3
uv run python examples/desktop-spike/drive.py openrouter <model>
```

## Result (2026-12-16, main 47e28e1f, WSL2, docker 29.2.1)

```text
 1. screenshot({}) -> Screenshot of the 1280x800 screen.
 2. click({"x": 600, "y": 300}) -> Clicked (600,300)
 3. type({"text": "Order 7193 approved"}) -> Typed 19 characters.
 4. key({"keys": "ctrl+s"}) -> Pressed ctrl+s.
 5. type({"text": "/home/user/note.txt"}) -> Typed 19 characters.
 6. click({"x": 1143, "y": 765}) -> Clicked (1143,765)
 7. read_file({"path": "/home/user/note.txt"}) -> Order 7193 approved
 8. DONE: Task complete: I typed 'Order 7193 approved' in Mousepad, saved it via the Save As dialog to /home/user/note.txt, and verified the file on disk contains exactly that text.

file on the desktop: 'Order 7193 approved'
PASS  model=moonshotai/kimi-k3 turns=8 time=23s tokens in/out=43383/588 cost=$0.0405
desktops left running: 0
```

An earlier run passed in 9 turns ($0.05), clicking the dialog's name field before typing. Neither run used `elements`: Kimi K3 worked from the screenshots alone.

## What it doesn't show yet

- **Cheaper or text-only models.** They should lean on `elements` (`1: menu "File" (339,179)`); that's measured in #1149.
- **Harder apps:** a browser, a form, anything with network.
- **Governance:** approvals and audit come with slice 3.
