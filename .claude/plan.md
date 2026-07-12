# Plan: Replace inline SVGs with Lucide icons

## Goal
Fix inconsistent icon sizes by using the Lucide icon library instead of hand-written inline SVGs.

## Approach
1. Load Lucide from a CDN in `base.html`.
2. Replace all inline SVGs in templates with `<i data-lucide="icon-name"></i>` markers.
3. Add `lucide.createIcons()` to `app.js` so icons render after dynamic content loads.
4. Add CSS to enforce consistent icon sizing and alignment.
5. Remove the inline `ICONS` map from `app.js`; keep only the inline spinner SVG (or switch it to a Lucide loader icon).

## Mapping of current icons to Lucide names
- Brand mark: `graduation-cap`
- Browse nav: `home`
- Shortlist nav: `bookmark`
- HEIs nav: `school`
- Tools nav: `settings`
- Search/hero: `search`
- Stat open: `check-circle`
- Stat total: `refresh-cw`
- Stat universities: `school`
- Stat supervisors: `user`
- External link: `external-link`
- Add/plus: `plus`
- Calendar: `calendar`
- Globe: `globe`
- Dollar: `banknote`
- Mail: `mail`
- Arrow back: `arrow-left`
- Document: `file-text`
- Trash/expire: `trash-2`
- Refresh: `refresh-cw`
- Close: `x`
- Alert: `alert-circle`
- Check: `check`
- Spinner: use a custom inline spinner or Lucide `loader-2` with CSS animation

## Files to change
- `phd_search/webapp/templates/base.html` — load Lucide script + icon markers.
- `phd_search/webapp/templates/index.html` — replace SVGs.
- `phd_search/webapp/templates/_filters.html` — replace SVGs.
- `phd_search/webapp/templates/shortlist.html` — replace SVGs.
- `phd_search/webapp/templates/detail.html` — replace SVGs.
- `phd_search/webapp/templates/tools.html` — replace SVGs.
- `phd_search/webapp/templates/heis.html` — replace SVGs.
- `phd_search/webapp/templates/add_hei.html` — replace SVGs.
- `phd_search/webapp/static/style.css` — icon sizing/alignment rules.
- `phd_search/webapp/static/app.js` — call `lucide.createIcons()`; simplify icons map.

## Tests
- Smoke-render pages and run `pytest` + `ruff`.
