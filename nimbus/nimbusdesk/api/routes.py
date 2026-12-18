from aiohttp import web

from nimbus.nimbusdesk.api.handlers import service
from nimbus.nimbusdesk.api.handlers.create_ticket import create_ticket


def routes():
    return [
        web.get("/health", service.health),
        web.get("/v1/account", service.get_account),
        web.get("/v1/services", service.list_services),
        web.get("/v1/status/{service_id}", service.get_status),
        web.get("/v1/tickets/{ticket_id}", service.get_ticket),
        web.post("/v1/tickets", create_ticket),
        web.post("/admin/faults", service.set_fault),
        web.post("/admin/reset", service.reset),
        web.get("/admin/tickets", service.admin_tickets),
    ]
