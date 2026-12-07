# qret-cli-bundle

This package downloads a platform-specific `qret` CLI archive from GitHub Releases and appends its directory to `PATH` when imported.

```python
import qret_cli_bundle
```

## Use qret from quri-compiler

Set `QRET_CLI_BUNDLE_SOURCE=quri-compiler` to download `qret` from the latest release of
[QunaSys/quri-compiler](https://github.com/QunaSys/quri-compiler) instead.
That repository is private, so also set `GITHUB_TOKEN` or `GH_TOKEN` to a token that can read it.

```sh
QRET_CLI_BUNDLE_SOURCE=quri-compiler GH_TOKEN=$(gh auth token) python -c "import qret_cli_bundle"
```

It is installed in `qret_cli_bundle/bundle-quri-compiler/`, separate from the default bundle.
Delete that directory to get a newer release.
Builds exist for Linux x86_64 (glibc 2.39 or later, e.g. Ubuntu 24.04), macOS arm64 and Windows x86_64.
