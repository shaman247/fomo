"""A web server that is a local folder: the real scripts of ssh_publish.Server, run without ssh."""
import os
from pathlib import Path
import shlex
import stat
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ssh_publish import ConnectionLost, PublishError, Server


class LocalServer(Server):
    def __init__(self, home):
        self.home, self.tools = Path(home) / 'home', Path(home) / 'tools'
        self.root = self.home / 'public_html'
        self.root.mkdir(parents=True)
        self.tools.mkdir()
        super().__init__(['sh', '-c', 'cd "$0" && PATH="$1:$PATH" && export PATH && eval "$2"',
                          str(self.home), str(self.tools)])
        self.live = []  # site paths, in the order they went live
        self.steps = []
        self.before_switch = None  # called when everything is staged and nothing is live yet
        self.lose = ()  # steps after which the connection is gone; 'all': there is none

    def replace_tool(self, name, script):
        """Put a script in front of one of the server's own programs."""
        path = self.tools / name
        path.write_text(f'#!/bin/sh\nPATH={shlex.quote(os.environ["PATH"])}\n{script}\n')
        path.chmod(path.stat().st_mode | stat.S_IXUSR)

    def restore_tools(self):
        for path in self.tools.iterdir():
            path.unlink()

    def run(self, script, send=None):
        if 'all' in self.lose:
            raise ConnectionLost('no route to host')
        return super().run(script, send)

    def stage(self, stage, files):
        self.steps.append('stage')
        super().stage(stage, files)
        if 'stage' in self.lose:
            self.lose = ('all',)
            raise ConnectionLost('connection lost')

    def switch(self, stage):
        self.steps.append('switch')
        if self.before_switch:
            self.before_switch()
        try:
            live = super().switch(stage)
        except PublishError as error:
            self.live += error.output.splitlines()
            raise
        self.live += live
        if 'switch' in self.lose:  # it went through, but nobody heard
            raise ConnectionLost('connection lost', '')
        return live

    def files(self, directory=''):
        root = self.root / directory
        return {str(p.relative_to(root)): p.read_text() for p in sorted(root.rglob('*')) if p.is_file()}

    @property
    def leftovers(self):
        return [p.name for p in self.home.iterdir() if p != self.root]
