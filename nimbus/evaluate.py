"""Совместимая точка входа для прежних команд и средств чтения отчётов."""

from nimbus.eval.cli import main
from nimbus.eval.report import median_or_none as _median
from nimbus.eval.report import summary_markdown as summary_markdown

__all__ = ["_median", "summary_markdown"]

if __name__ == "__main__":
    main()
