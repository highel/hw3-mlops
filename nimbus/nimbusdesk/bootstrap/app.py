from operetta.app import Application
from operetta.integrations.aiohttp.providers import AIOHTTPServiceRequestProvider
from operetta.integrations.aiohttp.service import AIOHTTPService

from nimbus.api.http import request_errors
from nimbus.nimbusdesk.api.routes import routes
from nimbus.nimbusdesk.bootstrap.providers.tickets import NimbusDeskProvider


def build_application(host: str, port: int, static_root: str) -> Application:
    return Application(
        AIOHTTPService(
            address=host,
            port=port,
            routes=routes(),
            inner_middlewares=[request_errors],
            static_files_root=static_root,
            docs_title="NimbusDesk domain API",
            docs_servers=("/",),
        ),
        di_providers=[NimbusDeskProvider(), AIOHTTPServiceRequestProvider()],
        warmup_dependencies=True,
        log_level="info",
    )
