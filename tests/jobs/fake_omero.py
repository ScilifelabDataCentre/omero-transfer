"""A fake `omero` CLI for job tests: answers by command, records every call."""

from omero_transfer.cli import CommandResult, OmeroCli
from omero_transfer.stream import StreamResult


class FakeOmero:
    def __init__(self):
        self.calls = []  # (session_dir, args)
        self.refuse_login = False
        self.refuse_users = set()
        self.bad_groups = {}  # group -> omero output of the failed switch
        self.usage = CommandResult(0, "1000\n")
        self.alive = True
        self.group = "lab"
        self.stream_lines = []
        self.stream_returncode = 0
        self.on_stream = None  # called with (args) before returning
        self.on_call = None  # called with (args) by every short command

    def runner(self, args, env, timeout=None):
        args = list(args)[1:]
        self.calls.append((env["OMERO_SESSIONDIR"], args))
        if self.on_call:
            self.on_call(args)
        if args[0] == "login":
            if self.refuse_login or args[args.index("-u") + 1] in self.refuse_users:
                return CommandResult(1, "", "Password check failed")
            return CommandResult(0, "", "Created session")
        if args[:2] == ["sessions", "group"]:
            if len(args) == 3:
                if args[2] in self.bad_groups:
                    return CommandResult(1, "", self.bad_groups[args[2]])
                self.group = args[2]
            if not self.alive:
                return CommandResult(1, "", "No session")
            return CommandResult(0, "ExperimenterGroup:5\n")
        if args[:2] == ["fs", "usage"]:
            return self.usage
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

        def cli(server, session_dir, *, deadline=None):
            return OmeroCli(
                session_dir,
                default_port=server.port,
                runner=fake.runner,
                streamer=fake.streamer,
                deadline=deadline,
            )

        monkeypatch.setattr("jobs.models.OmeroServer.cli", cli)
        return self
