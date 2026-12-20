"""Leaf contract package: shared DTOs with no transport or UI dependencies.

The pydantic request/response models live here so both the HTTP transport
(``api``) and the client gateway (``gateway``) import a single definition
without dragging FastAPI/CoreStack into the APK closure (R-DEP-02).
"""
