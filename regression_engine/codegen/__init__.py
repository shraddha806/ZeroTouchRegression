"""Playwright script generation.

The generator is imported lazily so that `codegen.registry` (used by the
execution engine) does not pull in the AI agent modules.
"""

__all__ = ["PlaywrightScriptGenerator", "find_case_dir"]


def __getattr__(name: str):
    if name in __all__:
        from regression_engine.codegen import script_generator

        return getattr(script_generator, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
