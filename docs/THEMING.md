# Level theme

`settings.theme` of a course map holds the editor's choices for one level. It is
optional: without it (or with the defaults) the level looks as it always did, and
the stored settings have no `theme` key, so publication hashes do not change.

```json
{
  "version": 1,
  "preset": "rumbos | fontur",
  "componentColor": "#FFC425",
  "brandName": "La región de los encuentros",
  "fonts": {
    "heading": { "kind": "builtin", "id": "rumbos | nunito-sans | verdana" },
    "body": { "kind": "upload", "regularAssetId": "<uuid>", "boldAssetId": null }
  }
}
```

Write it with `PUT /course-maps/{id}/appearance`, or send `theme` when creating
the map with `POST /course-maps`. Colours are not stored: the frontend derives them.

## Uploaded fonts

`POST /assets` with `kind=font`, `file` and `rightsDeclared=true` (`title` is
optional). The file is untrusted input:

- WOFF2 only, at most 300 KB (`ASSETS_MAX_FONT_BYTES`);
- the Brotli stream is expanded under a 4 MB cap before fontTools parses it;
- the client's file name and content type are ignored; it is stored by id;
- served as `font/woff2`, `nosniff`, immutable, `Access-Control-Allow-Origin: *`;
- `uploaded_by_sub` and `rights_declared_at` record who declared the licence.

A level names at most two files for headings and two for body text. A font in use
by a map or a publication cannot be deleted.

## Debt before production

- **Permissions.** The only roles are editor and student, and "editor" includes
  teachers. Any editor can upload a font and brand a level. Production should
  restrict both to administrators.
- **Licences.** The declaration is the uploader's word; nothing verifies it.
- **Export/import.** Uploaded fonts do not travel in a `.rumbos` archive; one that
  names them is refused (`theme_font_not_portable`).
