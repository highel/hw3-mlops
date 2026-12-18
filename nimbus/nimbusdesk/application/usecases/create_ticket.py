import asyncio
import hashlib
import json
from dataclasses import asdict

from operetta.ddd import DependencyFailureError, DependencyUnavailableError

from nimbus.nimbusdesk.application.commands.create_ticket import CreateTicketCommand
from nimbus.nimbusdesk.application.ports.ticket_writes import TicketWrites
from nimbus.nimbusdesk.application.results.create_ticket import CreateTicketResult


class CreateTicket:
    def __init__(self, writes: TicketWrites):
        self._writes = writes

    async def execute(self, command: CreateTicketCommand) -> CreateTicketResult:
        fingerprint = hashlib.sha256(
            json.dumps([command.user_id, asdict(command.draft)], ensure_ascii=False, sort_keys=True).encode()
        ).hexdigest()
        fault = await self._writes.take_fault()
        if fault == "fail_before_commit":
            raise DependencyUnavailableError("simulated failure before commit")

        result = await self._writes.create_or_replay(command, fingerprint)
        if fault == "drop_after_commit":
            raise DependencyFailureError("simulated lost response after commit")
        if fault == "delay_after_commit":
            await asyncio.sleep(60)
        return result
