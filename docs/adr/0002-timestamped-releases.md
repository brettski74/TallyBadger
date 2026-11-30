# Releases are named by timestamp, not semver

A **Release** is named by the UTC time it was cut (`YYYYMMDD-HHMM`, e.g. `20261130-0637`), and that one string is the git tag, the container image tag and the version the app reports. The owner rejected semver because, with AI-paced delivery, deciding major/minor/patch on every release is overhead that buys nothing for a single-owner app with no downstream API consumers. `pyproject.toml`'s version is therefore not meaningful. Compatibility is signalled elsewhere: the snapshot `format_version` and the SQL migration sequence.
