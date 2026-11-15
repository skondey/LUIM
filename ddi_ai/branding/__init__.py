"""Branding: Default_Branding data, Org_Branding, User_Branding_Override and resolution.

Modules (design Part A-C, luim-rebrand-and-custom-branding):

- ``fields``: the Branding_Field registry of Req 21.1 and the field groups built from it.
- ``text``: NFC normalisation, code-point length, control characters, greeting placeholders.
- ``fonts``: the font manifest (``assets/fonts/fonts.json``), the Allowed_Font_List startup
  check, font file lookup for the renderer and CSS fallback stacks.
- ``contrast``: the shared contrast algorithm (linearisation table, ratio, mixing, HSL and the
  Req 29.2 lightness procedure). ``ddi_ai.brand.kit.contrast_ratio`` delegates to it.
- ``derive``: the derived palette and its CSS custom properties.
- ``pairs``: the Contrast_Pairs and the Contrast_Check.
- ``resolve``: pure resolution of Default_Branding, Org_Branding and a User_Branding_Override
  into the Effective_Branding (locks, empty-is-set, list fields, the Req 22.10 colour fallback),
  and the public, certificate and render views.
- ``validate``: submission validation (design Part A steps 1-5) and the 422 body.
- ``assets``: Brand_Asset inspection (``inspect_image``), metadata-free re-encoding, storage
  under ``branding/assets/<uuid4>.<ext>``, the Logo representative colour, the cleanup-on-failure
  upload helper and the garbage-collection selection (design Part C).
- ``plate``: the Logo plate rule ``logo_plate(rep, surface, candidates)``.
- ``defaults``: the Default_Branding loader (``load_default_branding``), its error
  (``DefaultBrandingError(path, field, reason)``), ``default_version`` and the image checks
  shared with ``check_images``.
- ``check_images``: the CI check of every image ``default.json`` references
  (``python -m ddi_ai.branding.check_images``).
- ``store``: the ``BrandingStore`` protocol with ``SqlBrandingStore`` (``org_branding``,
  ``user_branding_override``, ``brand_assets``) and ``InMemoryBrandingStore``; version
  compare-and-set writes, audit entries in the same transaction, and the asset GC source.
- ``service``: ``BrandingService`` (public, effective and Org reads, validated Org and override
  writes and resets, the Admin reset of an override, uploads, Org names) with its audit
  entries, and the replaced-Default contrast alert.
- ``startup``: ``check_branding_startup(config)``, the Default_Branding and Allowed_Font_List
  checks that ``create_app()`` and Celery worker start run.

The package imports nothing at load time, so each module can be imported on its own.
"""
