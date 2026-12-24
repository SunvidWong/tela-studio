"""Prompt tooling for Tela Studio.

The package contains three independent modules:

* :mod:`app.prompts.h3_compile` - deterministic MiniMax H3 prompt compiler,
  patcher and validator ("code fallback" hard structure).
* :mod:`app.prompts.coach` - format-anchor guard for prompt expansion
  (``extract_format_anchors``, reasoning-leak detection, rewrite-once loop).
* :mod:`app.prompts.shot_qa` - six-item per-shot QA reviewer template used by
  the review VLM runner.

Design notes: the modules are written from Tela's own H3 prompt rules and the
design ideas documented for AI-Short-Drama-Studio (MIT).  No upstream source
code or skill prose was copied.
"""

__all__ = ["coach", "h3_compile", "shot_qa"]
