<div align="center">

# kaufland-api

**Download your Kaufland Card receipts as PDF, JPG, HTML and JSON with a Python CLI.**<br>
An archive of your digital receipts on your own disk, sorted by month and day.

[![CI](https://github.com/BlackDark/kaufland-api/actions/workflows/ci.yml/badge.svg)](https://github.com/BlackDark/kaufland-api/actions/workflows/ci.yml)
[![License](https://img.shields.io/github/license/BlackDark/kaufland-api)](LICENSE)

[Usage](docs/usage.md) · [Contributing](CONTRIBUTING.md)

</div>

## Why

The Kaufland app keeps your receipts but returns no printable file to archive.

- **Printable files**: each receipt as a full-length JPG and an A4 PDF.
- **Raw data kept**: the transaction JSON is stored untouched.
- **Password stays with you**: you log in yourself in a browser; only a refresh token is saved.
- **Resumable**: receipts already complete on disk are skipped.

## Install

Needs [uv](https://docs.astral.sh/uv/) and Python 3.15.

```sh
git clone https://github.com/BlackDark/kaufland-api && cd kaufland-api
uv sync --locked && uv run kaufland install-browser
uv run kaufland login --country DE --language de
uv run kaufland download
```

Every command and option: [docs/usage.md](docs/usage.md).

## Features

### Download and export

- **All receipts** bought with a scanned Kaufland Card, refunds included.
- **Date filters**: this month, last month, this year, or `--since` and `--until`.
- **PDF folder**: a second `YYYY/MM` tree with the PDFs only.
- **Offline rebuild**: recreate HTML, JPG and PDF from saved JSON.

It also has a [Python API](docs/usage.md#python-api).

## More

- [Contributing](CONTRIBUTING.md): `mise run check`. Issues and PRs are welcome.

## Legal Notice

This application is an open source project written in Python. It uses
interfaces of the Kaufland Card application, owned by **Kaufland**. The
application was created solely for educational purposes and is not affiliated
with Kaufland. The creator of the application is not affiliated with Kaufland
in any way and does not derive any financial benefits from this project. All
trademarks, trade names, and logos are the property of their respective
owners. Users use the application at their own risk.

---

<p align="center">
<a href="https://github.com/BlackDark/kaufland-api/issues/new">Report a bug</a> · License: <a href="LICENSE">GPL-3.0</a>
</p>
