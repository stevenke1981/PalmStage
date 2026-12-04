import pytest
from PySide6.QtWidgets import QApplication


@pytest.fixture(scope="session")
def qt() -> QApplication:
    return QApplication(["PalmStage tests", "-platform", "offscreen"])
