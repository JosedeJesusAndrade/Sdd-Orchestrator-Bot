"""Shared Flet UI data layer (APK + dev workshop): controllers/DTOs, ZERO widgets.

Everything under :mod:`flet_app.data` is UI-runtime free (``import flet`` is
forbidden here) so the controllers can be unit-tested and reused by the shared
``flet_app`` UI without a live Flet client. Widgets, layout, theme and copy
belong to ``flet_app/``, never to this package.
"""
