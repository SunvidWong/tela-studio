import os
import re
from dataclasses import dataclass
from pathlib import Path

from .base import ProviderNotConfigured


@dataclass(frozen=True, repr=False)
class SecretRef:
    name: str
    root: Path = Path(
        os.getenv("TELA_WORKBENCH_ROOT", str(Path.home() / "TelaStudio"))
    ) / "secrets"

    def resolve(self) -> str:
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]*", self.name):
            raise ProviderNotConfigured("invalid secret reference")
        value = os.getenv(self.name, "").strip()
        if not value:
            try:
                root = Path(self.root).resolve(strict=True)
                path = (root / self.name).resolve(strict=True)
                if path.parent == root and path.is_file():
                    value = path.read_text(encoding="utf8").strip()
            except (OSError, RuntimeError, UnicodeError):
                pass
        if not value or not value.isascii() or not value.isprintable():
            raise ProviderNotConfigured("missing or invalid credential")
        return value
