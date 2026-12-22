# Contributing

## Development

While working, run `./dev check`. Before opening a pull request, run `./dev full`
(needs Docker). Other commands are in `README.md`.

Model changes require an Alembic migration. Business logic belongs in
`app/services/`; Telegram handlers should stay focused on interaction flow.

## Sensitive Data

Do not commit `.env`, database dumps, Telegram chat IDs from a private
deployment, real geo coordinates for a private room, bot tokens, invite links, or
private form URLs.
