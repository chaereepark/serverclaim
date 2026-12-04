# Contributing

Bug reports, ideas and pull requests are welcome.

## Before you open something

- **Security problem?** Do not open an issue: see [SECURITY.md](SECURITY.md).
- **Bug?** Open an issue with the bug template. `serverclaim doctor` output and the `--brief` line of the
  host in question help most. Replace real host names and paths if you like.
- **Bigger change** (a new status word, a new command, a config key)? Open an issue first so we can agree
  on the shape before you write it.

## Development

```sh
git clone https://github.com/chaereepark/serverclaim && cd serverclaim
uv venv && uv pip install -e '.[dev,desktop]' yapf pylint isort
.venv/bin/python -m pytest -q          # no network, no real hosts
```

Tests replace the ssh probe with recorded output, so they never touch a server, your crontab or your
desktop. A new rule or status needs a test next to the similar ones in `tests/`.

Style is the [Google Python Style Guide](https://google.github.io/styleguide/pyguide.html), settings in
`pyproject.toml`:

```sh
.venv/bin/isort src tests tools && .venv/bin/yapf -ir src tests tools && .venv/bin/pylint src tests tools
```

If you change what the dashboard or the CLI shows, regenerate the images from the fictional demo hosts:
`python tools/render_docs.py`, `python tools/render_gif.py` (needs google-chrome and ffmpeg) and `python tools/render_icons.py`.

## Pull requests

- One topic per pull request, with tests passing and pylint clean.
- Say what changes for the user, and add a line to `CHANGELOG.md` under an "Unreleased" heading.
- Keep it working with nothing installed on the servers: ssh, bash, `ps` and `nvidia-smi` only.
- Never put real host names, IPs, user names or log contents in tests, docs or images.

By contributing you agree that your work is released under the [Apache License 2.0](LICENSE) and that you
follow the [Code of Conduct](CODE_OF_CONDUCT.md).
