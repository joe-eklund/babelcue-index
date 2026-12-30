# Babelcue Index

[![CI](https://img.shields.io/github/actions/workflow/status/joe-eklund/babelcue-index/ci.yml?branch=main&label=build)](https://github.com/joe-eklund/babelcue-index/actions/workflows/ci.yml?query=branch%3Amain)
[![Known vulnerabilities in the image](https://img.shields.io/endpoint?url=https%3A%2F%2Fraw.githubusercontent.com%2Fjoe-eklund%2Fbabelcue-index%2Fbadges%2Fvulnerabilities.json)](https://github.com/joe-eklund/babelcue-index/tree/badges)
[![License](https://img.shields.io/github/license/joe-eklund/babelcue-index)](LICENSE)

An index of the movies and TV episodes that need forced subtitles, as a website with an API.

- **The community's index** will be at index.babelcue.com. It is not online yet.
- **Your own:** anyone can run one and decide what is in it. See
  [how to run your own](https://docs.babelcue.com/run-your-own-index/).

[Babelcue](https://github.com/joe-eklund/babelcue) is a separate app that scans the files you have and
recommends what to do about them. It works with or without an index.

Questions? Write to contact@babelcue.com or open an issue.

This is a first version: anyone can search and download everything, and only the admin can sign in.

## Run it on your computer

You need [uv](https://docs.astral.sh/uv/) and PostgreSQL 18.

```sh
export DATABASE_URL=postgresql://postgres:test@localhost:5432/postgres SITE_URL=http://localhost:8090 PORT=8090
uv run python -m app.cli import-sheet   # downloads the community sheet
uv run python -m app.cli setup-link     # a link for adding your passkey
uv run python -m app.main
```

## How it works

- Every report is stored separately. The verdict is worked out from them each time (`app/verdict.py`).
- `app/sheet.py` imports the [community sheet](https://docs.google.com/spreadsheets/d/1nAMVVnmk3vSaUiuFXcN7D0R69FHIP4tfIkTdThTkXEk).
  It takes only facts, never the notes. Only the first import takes over everything. Later ones show what has changed, and the admin decides.
- `/api/v1/search` and `/api/v1/titles/{id}` look up single titles. The `/api` page describes the whole API.
- `/api/v1/titles.json` is everything in one file, the same for everyone. It answers with status 304 if
  nothing changed, and with 429 and `Retry-After` after too many requests from one address.

It does not host or share subtitle files. It only has facts about movies and shows.

## Put it on a server

To run your own, follow [the docs](https://docs.babelcue.com/run-your-own-index/).
[deploy/README.md](deploy/README.md) is how index.babelcue.com is set up, with nightly backups.

## Hide the community sheet

The admin page can hide everything that came from the sheet, and show it again. Nothing is deleted.

## If the community sheet is gone

The website works without it, because everything is in its own database and in the backups. If a check fails, the admin
page says why, and nothing changes. The same happens if much of the sheet is suddenly missing. If the sheet is gone for
good, say so there: the website then stops linking to it. If it has only moved, put its new number in `SHEET_ID`.
`python -m app.cli import-sheet --file sheet.xlsx` reads a saved copy.

## IMDb and TMDB numbers

With `FIND_NUMBERS=true`, the website asks Wikidata for them in the background, 50 titles at a time.
`python -m app.cli find-numbers` does it at once. Only a clear match is saved; the admin page lists the rest.

## Announcements

For something urgent, the admin page has an announcement that shows at the top of every page right away.

## License

The code is under the [AGPL-3.0](LICENSE). `app/static/swagger/` is
[Swagger UI](https://github.com/swagger-api/swagger-ui) (Apache-2.0). Some icons come from [Lucide](https://lucide.dev) (ISC license).
The fonts have their licenses next to them in `app/static/`.

## Tests

```sh
podman run -d --rm --name babelcue-index-db -p 127.0.0.1:55434:5432 -e POSTGRES_PASSWORD=test docker.io/library/postgres:18
uv run playwright install chromium
uv run pytest -n 4
```
