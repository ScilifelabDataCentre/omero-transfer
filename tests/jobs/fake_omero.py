"""A fake `omero` CLI for job tests: answers by command, records every call."""

from omero_transfer.cli import CommandResult, OmeroCli
from omero_transfer.stream import StreamResult


class FakeOmero:
    def __init__(self):
        self.calls = []  # (session_dir, args)
        self.refuse_login = False
        self.alive = True
        self.group = "lab"
        self.stream_lines = []
        self.stream_returncode = 0
        self.on_stream = None  # called with (args) before returning

    def runner(self, args, env):
        args = list(args)[1:]
        self.calls.append((env["OMERO_SESSIONDIR"], args))
        if args[0] == "login":
            if self.refuse_login:
                return CommandResult(1, "", "Password check failed")
            self.group = args[args.index("-g") + 1]
            return CommandResult(0, "", "Created session")
        if args[:2] == ["sessions", "group"]:
            if not self.alive:
                return CommandResult(1, "", "No session")
            return CommandResult(0, "ExperimenterGroup:5\n")
        if args[:2] == ["obj", "get"]:
            return CommandResult(0, f"{self.group}\n")
        return CommandResult(0, "")

    def streamer(self, args, env, on_line, should_stop):
        args = list(args)[1:]
        self.calls.append((env["OMERO_SESSIONDIR"], args))
        if self.on_stream:
            self.on_stream(args)
        for line in self.stream_lines:
            on_line(line)
            if should_stop():
                return StreamResult(-15, True)
        return StreamResult(self.stream_returncode, False)

    def commands(self):
        return [args[0] if args[0] != "transfer" else args[1] for _, args in self.calls]

    def install(self, monkeypatch):
        fake = self

        def cli(server, session_dir):
            return OmeroCli(
                session_dir,
                default_port=server.port,
                runner=fake.runner,
                streamer=fake.streamer,
            )

        monkeypatch.setattr("jobs.models.OmeroServer.cli", cli)
        return self
