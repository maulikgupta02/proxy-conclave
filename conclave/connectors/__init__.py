from collections.abc import Callable

from conclave.connectors.base import Connector, ConnectorError, Inbound, outbound_text
from conclave.connectors.recall import RecallConnector

# Provider name -> factory. Add a native Zoom/Meet/Teams adapter by subclassing Connector and registering it here.
REGISTRY: dict[str, Callable[[], Connector]] = {"recall": RecallConnector}

__all__ = ["REGISTRY", "Connector", "ConnectorError", "Inbound", "outbound_text"]
