# Rich documentation in the Catalog

Descriptions in the Catalog (models, columns) and Glossary terms are **markdown**: bold, italics, code, lists,
tables, quotes, links and images. The browser renders them as React elements, never as raw HTML, so text in a
YAML file cannot inject scripts. Links may only be http(s), mailto or an in-app path; images only come from the
project's asset folder or an https address.

- **Edit docs** on a model (developers and up) opens a side-by-side editor for the model and each column, with
  a toolbar, image upload and doc-block insert. It writes the description into the model's properties YAML on
  your own branch (`PUT /catalog/node/description`), keeping comments, and multi-line text as a `|` block.
  Commit it from the Git page like any change. The editor shows the raw YAML text, so `{{ doc('name') }}`
  references are kept as written.
- **Doc blocks** are dbt `{% docs name %}` blocks in `.md` files. The editor lists the project's blocks, edits
  one in place, or creates a new one in `models/docs.md` (`GET /catalog/docs`, `PUT /catalog/docs/{name}`).
- **Images** go to the first folder in `asset-paths` of `dbt_project.yml` (default `assets/`) and are served
  from `GET /catalog/assets/{path}`: png, jpg, gif, webp and svg only, up to 5 MB, SVGs sandboxed by CSP.
  Reference them as `![alt](assets/er.png)`.
- The page shows your edit at once; dbt itself picks the text up on the next parse or run.
- Tables and cards show a plain one-line version of the markdown.

Not covered: editing source and exposure descriptions, and a `.md` page per model (`docs/` overview).

## Which environment

Edit docs, Edit labels and Edit details follow the environment picker like the rest of the Catalog: they appear only in Development (your own branch). Staging and Production are read-only checkouts, so Edit docs and Edit labels are hidden there,
and Edit details only offers the governance fields that are kept in the app.
