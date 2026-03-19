"""Shared cross-service infrastructure for LabDAQ.

Root ``src.core`` is intentionally limited to contracts, config, logging, path
resolution, and runtime identity helpers. Service-owned runtime logic should
live under ``src.core.services.<service>``.
"""
