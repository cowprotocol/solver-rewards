"""Easy universal log configuration"""

import logging.config
from logging import Logger
from pathlib import Path

from src.utils.print_store import PrintStore

# Resolved directly (instead of via IOConfig) so that importing the logger does not
# require NETWORK to be one of the EVM networks, e.g. for the Solana payout script.
LOG_CONFIG_FILE = Path(__file__).parent.parent / Path("logging.conf")


def set_log(name: str) -> Logger:
    """Removes redundancy when setting log in each file"""

    log = logging.getLogger(name)

    logging.config.fileConfig(
        fname=LOG_CONFIG_FILE.absolute(),
        disable_existing_loggers=False,
    )
    return log


log_saver = PrintStore()
