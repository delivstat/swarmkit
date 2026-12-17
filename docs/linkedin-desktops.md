---
title: LinkedIn post for disposable desktops and desktop stacks
description: A short post announcing disposable desktops and desktop stacks (runtime 1.280.0), with links to the guides. Plain text, ready to paste.
---

# LinkedIn post: disposable desktops

Paste as plain text. Upload `docs/site/img/desktops/desktop-stack-demo.mp4` natively with it, and
consider moving the desktop-stacks guide link to the first comment.

**Where the numbers come from:**
- **"8 turns, about 25 seconds and about five cents":** the Kimi K3 spike (`examples/desktop-spike/`),
  an editor task run twice (8 turns, 23 s, $0.04; 9 turns, 25 s, $0.05).
- **The video:** scripted moves (`just demo-desktop-order-desk`), and the post says so. No real model
  has run the order-desk flow; don't claim one has.

---

Some of the work we'd like agents to do lives in apps with no API: an internal admin screen, a legacy desktop tool, a web form nobody will ever wrap in an endpoint.

So in SwarmKit, an agent can now get its own disposable computer.

It creates a sandboxed Linux desktop, works it the way a person would (it reads a screenshot, clicks, types), and throws it away when the task is done. Every action is governed and audited like any other tool call.

The part I'm proudest of is what comes with the desktop. Real tasks rarely need an empty machine: they need the app under test, its database, a mock of some third-party API. So a desktop can come up with a stack, a compose file of the services it needs, started with it and removed with it.

▸ You write the stack and reference it from the workspace, or pin one to a skill so each team's agent gets exactly its own setup.
▸ Or the agent writes its own. It's checked against a closed list of what's allowed, so privileged containers, host mounts and unpinned images are refused, with every reason given at once. Then a person reads every file and approves it, and the desktop runs exactly what was approved.
▸ No network by default. An allowlist opens named hosts, and the host's own network (VPN included) is there when you need it, behind an approval.
▸ A desktop shuts itself down at its time limit, even if SwarmKit itself has crashed.

In a live test, Kimi K3 on OpenRouter wrote a line in a text editor, saved the file through the app's own dialog, and checked it on disk. It took 8 turns, about 25 seconds and about five cents.

The video in the guide shows the longer flow, recorded with scripted moves so it's repeatable: an agent's stack is refused, fixed, approved by a person, and then used in Firefox to mark an order shipped.

Guides:
Disposable desktops: https://delivstat.github.io/swarmkit/guides/disposable-desktops/
Desktop stacks, five recipes: https://delivstat.github.io/swarmkit/guides/desktop-stacks/
Every field and rule: https://delivstat.github.io/swarmkit/reference/desktops/

Open source, in swarmkit-runtime 1.280.0: https://github.com/delivstat/swarmkit

#AI #AIAgents #ComputerUse #MCP #OpenSource
