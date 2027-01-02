# Ravenport Skill and CLI

Public trading is closed. This package includes an optional wallet adapter with no configured authority. Start with `ravenport status`. Do not select a wallet until you have reviewed the sources, network and explicit spending limits.

Use this offline command in your installation to locate README.md, READ-36.md, EXECUTION.md, BUILD-OWS.md, SKILL.md, AUDIT.md, NOTICE.md and the examples.

```sh
python -IB -c 'from importlib.metadata import distribution as d; print(next(p.locate().resolve().parent for p in d("ravenport").files if str(p).endswith("share/doc/ravenport/READ-36.md")))'
```

The optional paired profile is read-only. The source-only limited adapter review is excluded from the wheel. The matching source archive contains the same guides in the skill directory, all software tests, build instructions, verification tools and dependency locks. Verify the publisher and source before use. Software is MIT and documentation is CC0-1.0. Third-party terms remain in effect.
