# Buttons and page headers

All buttons share one look, defined once in `frontend/src/index.css`: 32px minimum height, 13px text, weight 500, 7px radius, and `white-space: nowrap` so a label never wraps.

- **Variants:** secondary (default), `primary`, `danger`, `ghost`. Add `sm` for a compact button.
- **React helpers** (`frontend/src/components/ui.tsx`): `<Button variant icon size to|href>`, `<ActionBar>`, `<MenuButton>`. Plain `<button className="primary">` and `<a className="button">` render identically.
- **Page headers:** put the actions in `<ActionBar>` inside `.page-head`. Actions stay on one row, aligned right. Under 720px the primary action stays visible and the rest move into a "More" menu.
- **One primary per header.** Use `<MenuButton>` when several similar choices exist (for example "New environment" > Development / Staging / Production).
- **Wording:** sentence case, verb first, no leading "+" in the text. Use `<Icon name="plus" />` for create actions: "New pipeline", "New term", "New job".
- Compact in-text controls use `bare`, `link` or `icon` classes and are exempt from the minimum height.
- Cards: `.panel` contains its text (`min-width: 0`, `overflow-wrap: anywhere`); two and three column grids stack under 1100px. For ranked lists use `.rank-list` (ellipsis on names, two-line clamped messages that expand on click).
