# Hermes' interface files

Byte for byte from the published images of `NousResearch/hermes-agent`, MIT (`LICENSE` in
each directory). `tests/test_hermes_contract.py` pins their SHA-256 and checks the plugin
against them, so a changed interface shows here before it shows in an agent.

| Directory | Image (index digest) | Hermes commit |
|---|---|---|
| `v0.22.7` | `sha256:e6d81ae52ebf6a43efa529701405509f20054ba818f179ddd748bed4f8af584c` | `b200f5bc60e31588ba2cb60e288029c4a54ba5fa` |
| `v0.23.3` | `sha256:3e9fe4c6ef36490f43aa0d0d80f9df64e9c92a576eee3042f1a97c8813c05355` | `caafe5389ae585ef77387a962aee05b1bcf17029` |
| `v1.0.6` | `sha256:31757ca295c4f050a47c2712bf9f2dcb5bc5d0ce3478c9709aa730d81388638b` | `bfc3c81caa2837c53baa6930c3c9a458b1c0acc0` |

Hermes 0.22.7 has no `plugin_api.json`: its list of published names stands in
`plugin_validate_private_imports.py`. It has no `plugins_context.py` either; the class lies in
`plugins.py`. `package_init.py` is its `hermes_cli/__init__.py`, which names the version.

A new tested version: copy the same files from its image into a directory named after its
tag, and extend the pins in the test. Never edit a file here.
