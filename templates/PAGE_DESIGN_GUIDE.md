# Production Page Design Guide

Use this guide when adding or updating a Flask page. The approved hand-drawn Superdesign direction is now applied to the production templates and shared stylesheet.

## Visual style

- Keep the interface warm, tactile, readable, and practical for teachers.
- Use the CSS tokens in `static/styles.css`: warm paper `--bg`, surface `--surface`, ink `--ink`, muted ink `--muted`, tomato `--primary`, and the low/mid/high score colors.
- Use Kalam for headings and Patrick Hand for body copy, controls, and navigation. These fonts are loaded by `layout.html`.
- Reuse `.page-heading`, `.page-title`, `.lead`, `.card`, `.form-paper`, `.button`, `.button--secondary`, and `.muted` before adding new page-specific styles.
- Cards use hand-drawn asymmetric borders and crisp, hard-offset shadows. Keep decoration subtle and preserve clear reading surfaces.
- Keep layouts responsive. Stack controls and cards on narrow screens; place wide tables inside `.table-scroll`.
- Do not add Tailwind CDN or inline page-level CSS. Put reusable styles in `static/styles.css`.

## Flask template structure

- Create feature templates as `.html` files in this directory.
- Extend `layout.html`; do not add another document shell, header, footer, or `<main>`.
- Set the page title with `{% block title %}` and put page content in `{% block main %}`.
- Use `{% block main_width %}` only when the page needs the shared wide or authentication layout.
- `layout.html` already renders navigation, flash messages, and the footer. Do not duplicate them.
- Use `url_for()` for links and form actions. Preserve route names, methods, and form-field names.

```html
{% extends "layout.html" %}

{% block title %}Feature name{% endblock %}

{% block main %}
    <div class="page-heading">
        <h1 class="page-title">Feature name</h1>
        <p class="lead">Briefly explain what this page helps the user do.</p>
    </div>

    <section class="card" aria-labelledby="feature-section-title">
        <h2 id="feature-section-title" class="section-title">Section title</h2>
        <p class="muted">Supporting information.</p>
    </section>
{% endblock %}
```

## Forms, data, and accessibility

- Wrap forms in `.form-paper`; group controls with `.field-group`.
- Give every input a visible `<label>` with matching `for` and `id`; preserve server-side validation and autocomplete attributes.
- Use semantic headings, sections, lists, and tables. Keep heading levels in order and give data tables proper `<th>` headers.
- Keep keyboard focus visible, use meaningful link and button text, and never rely on color alone to communicate status.
- Render user-provided values through normal Jinja escaping. Do not mark user content `safe`.
- Show empty and error states clearly. Never add fabricated classroom or student records.
- Keep detector scores qualified as estimates, not proof of authorship; preserve the site's cautionary language.

## Adding a feature page

1. Add a route in `app.py` and pass only the data the page needs.
2. Create `templates/<feature>.html`, extending `layout.html` and using the shared classes above.
3. Add a reusable CSS rule to `static/styles.css` only when existing styles are insufficient.
4. Add or update tests for rendered content, form fields, validation, and empty/error states.
5. Run the relevant tests and `git diff --check`; review the page at desktop and mobile widths.
