# Security policy

## Supported versions

frayed is in alpha. Only the latest release on PyPI gets security fixes.

## Report a vulnerability

Please don't open a public issue. [Report it privately on GitHub](https://github.com/flnat/frayed/security/advisories/new) instead, with:

- the version of frayed, pytest, Python and your operating system
- the code that triggers the problem
- what happens, and what you expected

frayed runs inside your test process and changes your modules in memory. It is a vulnerability if frayed runs code that your tests would not run, writes outside pytest's own files, or sends data anywhere.

A missed race or a false alarm is not a vulnerability. Please open a normal issue for those.
