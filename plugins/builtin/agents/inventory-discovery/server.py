# plugins/builtin/agents/inventory-discovery/server.py
"""独立进程入口:python server.py。"""

import os

from engine.plugin_manager.grpc_server import serve
from plugin import InventoryDiscovery


if __name__ == "__main__":
    serve(InventoryDiscovery(), port=int(os.environ.get("INVENTORY_GRPC_PORT", "50061")))
