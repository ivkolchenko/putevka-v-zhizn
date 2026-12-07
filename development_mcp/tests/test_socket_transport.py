import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

import uvicorn
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from development_mcp.export import collect
from development_mcp.server import create_server
from development_mcp.service import Service
from .helpers import MemoryDatabase, NoNER, fixture


BRIDGE = Path(__file__).resolve().parents[2] / "deploy/mcp/putevka-mcp-session"
BRIDGE_FIXTURE = """
import runpy
import sys

path, socket_path = sys.argv[1:]
main = runpy.run_path(path)["main"]
main.__globals__["SOCKET_PATH"] = socket_path
sys.argv = [path]
raise SystemExit(main())
"""


@unittest.skipUnless(sys.platform == "linux", "requires Linux Unix sockets")
class SocketTransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_parallel_stdio_clients_share_one_socket_server(self):
        service = Service(MemoryDatabase(fixture()), NoNER(), "synthetic-protocol-test-secret-123456")
        app = create_server(service, socket_transport=True).streamable_http_app()
        with tempfile.TemporaryDirectory() as directory:
            if os.geteuid() == 0:
                # The bridge drops root before it opens the test socket.
                Path(directory).chmod(0o711)
            socket_path = str(Path(directory) / "mcp.sock")
            server = uvicorn.Server(uvicorn.Config(app, uds=socket_path, log_level="critical"))
            task = asyncio.create_task(server.serve())
            params = StdioServerParameters(
                command=sys.executable, args=["-I", "-c", BRIDGE_FIXTURE, str(BRIDGE), socket_path],
            )
            try:
                await asyncio.wait_for(self.wait_for_server(server), timeout=5)
                async with asyncio.timeout(90):
                    async with asyncio.TaskGroup() as clients:
                        for client in range(8):
                            clients.create_task(self.exercise_client(params, export=client == 0))
            finally:
                server.should_exit = True
                await asyncio.wait_for(task, timeout=5)

            process = await asyncio.create_subprocess_exec(
                params.command, *params.args[:-1], socket_path + ".missing",
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            message = {"jsonrpc": "2.0", "id": 0, "method": "ping"}
            stdout, stderr = await asyncio.wait_for(
                process.communicate((json.dumps(message) + "\n").encode()), timeout=5,
            )
            self.assertEqual(process.returncode, 1)
            self.assertEqual(stdout, b"")
            self.assertEqual(json.loads(stderr), {"code": "mcp_connection_failed"})

    @staticmethod
    async def wait_for_server(server):
        while not server.started:
            await asyncio.sleep(0.01)

    async def exercise_client(self, params, *, export):
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = (await session.list_tools()).tools
                self.assertEqual({tool.name for tool in tools}, {
                    "describe_dataset", "list_cases", "get_case", "export_case",
                })
                result = await session.call_tool("list_cases", {"program": "main"})
                self.assertFalse(result.isError)
                case_id = result.structuredContent["cases"][0]["case_id"]
                if export:
                    case = await collect(session, case_id)
                    self.assertGreater(len(case["records"]), 1)
                    self.assertNotIn("ivan@example.org", str(case))
