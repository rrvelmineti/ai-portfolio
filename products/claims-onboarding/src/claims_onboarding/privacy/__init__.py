"""Privacy (Spec 1 Phase 4; ADR 0012): what each column holds, and a masked copy of every
row that is safe to show a model.

- ``classify``: each column's PII type, with a confidence and how it was decided.
- ``surrogate``: format-preserving surrogates (deterministic per file, no type labels),
  year-only dates that keep their shape, ZIP3.
- ``mask``: the masked rows and the values-free privacy report.
- ``service``: masking files, corrections, and ``build_model_context`` (the only way to
  build model input from a claims file).
"""
