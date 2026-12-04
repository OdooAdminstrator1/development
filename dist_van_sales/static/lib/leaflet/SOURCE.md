# Leaflet 1.9.4 (bundled, SDD-13)

- Source: npm registry tarball `https://registry.npmjs.org/leaflet/-/leaflet-1.9.4.tgz`, downloaded 2026-11-23 with
  the owner's approval (assignment of 2026-11-23, "download and bundle Leaflet 1.9.4 for the SDD-13 map").
- Tarball integrity checked against the registry metadata before use:
  - `sha512-nxS1ynzJOmOlHp+iL3FyWqK89GtNL8U8rvlMOsQdTTssxZwCXh8N2NB3GDQOL+YR3XnWyZAxwQixURb+FA74PA==` (match)
  - sha1 `23fae724e282fa25745aff82ca4d394748db7d8d` (match)
- License: BSD-2-Clause, see `LICENSE` (copied unchanged from the package).
- Files copied unchanged from `package/dist/` (SHA-256):

| File | SHA-256 |
|---|---|
| leaflet.js | db49d009c841f5ca34a888c96511ae936fd9f5533e90d8b2c4d57596f4e5641a |
| leaflet.css | a7837102824184820dfa198d1ebcd109ff6d0ff9a2672a074b9a1b4d147d04c6 |
| LICENSE | 53e8dc25862014e4324741ca18fbe3611e11d42ef69f59f86ea8c5389647d4cb |
| images/layers-2x.png | 066daca850d8ffbef007af00b06eac0015728dee279c51f3cb6c716df7c42edf |
| images/layers.png | 1dbbe9d028e292f36fcba8f8b3a28d5e8932754fc2215b9ac69e4cdecf5107c6 |
| images/marker-icon-2x.png | 00179c4c1ee830d3a108412ae0d294f55776cfeb085c60129a39aa6fc4ae2528 |
| images/marker-icon.png | 574c3a5cca85f4114085b6841596d62f00d7c892c7b03f28cbfa301deb1dc437 |
| images/marker-shadow.png | 264f5c640339f042dd729062cfc04c17f8ea0f29882b538e3848ed8f10edb4da |

The browser loads these files from Odoo (`/dist_van_sales/static/lib/leaflet/…`); there is no runtime CDN. Map tiles
come from the URL in the system parameter `dist_van_sales.map_tile_url` (Part 07; default OpenStreetMap).
