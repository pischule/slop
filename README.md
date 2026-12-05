# slop

Assorted small projects.

- **[kz-iin-editor](./kz-iin-editor/)** — in-browser editor for the patronymic
  field of a Kazakh IIN certificate PDF: finds `null` and replaces it in place,
  without uploading the file anywhere. TypeScript, Vite, pdf.js + pdf-lib.
  [Live version](https://kz-iin-editor.website.yandexcloud.net/)
- **[rw-parser](./rw-parser/)** — CLI that reports free lower/upper berths for a
  route on `pass.rw.by`, plus a monitor that sends an ntfy notification when
  lower berths appear. Python, stdlib + `requests`.
- **[stickers-export](./stickers-export/)** — Telegram bot that exports entire
  sticker packs as ZIP archives. Python, `python-telegram-bot`, `uv`.

Each project has its own README with setup and usage details.

## License

MIT — see [LICENSE](./LICENSE).
