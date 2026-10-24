"""Turn the daily TEJ exports (one ZIP per dataset) into one CSV per stock.

Independent of dplan, standard library only. See tejprep.split and `python -m tejprep`.
"""

from tejprep.split import DatasetReport, PrepError, prepare, split_text

__all__ = ["DatasetReport", "PrepError", "prepare", "split_text"]
