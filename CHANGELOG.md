# url-bin changelog

## v1.2.0 — 2026-12-26
- Bunkr album links (/a/...) download every file in the album (already
  supported via gallery-dl resolving; same-named album files no longer
  overwrite each other).

## v1.1.0 — 2026-12-26
- Per-site cookie files: `cookies-youtube.txt`, `cookies-twitter.txt`,
  `cookies-instagram.txt`, `cookies-tiktok.txt`, `cookies-facebook.txt`
  (each wins over shared `cookies.txt` for its site; gallery-dl included).
- YouTube picker: "Audio only (MP3)" always offered; restricted 360p-only
  lists retry via TV/VR clients for full qualities.
- Version shown in /start.

## v1.0.0 — 2026-12-25
- Bunkr fix (IPv4, fresh-link retries, host-naming errors).
- BornToBeFuck + BoldWebSeries extractors; universal fallback for any site
  (page scrape, embeds, yt-dlp, gallery-dl, browser sniffing; ads/junk
  rejected, short clips never sent).
- Speed: concurrent fragments + parallel range downloads.
- 4x4 contact-sheet video thumbnails (thumbnail only, no preview photo);
  fast-path stream optimizing.
- YouTube quality picker (qualities + sizes as buttons, user selects);
  needs Deno + yt-dlp-ejs on the VPS and cookies-youtube.txt exported from
  a private window.
