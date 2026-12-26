"""Put complete files on the web server over SSH. Shared by the three uploaders:

- pipeline/uploader.py               data files after an export, and the public dataset
- scripts/upload_public_html.py      the built site (dist/)
- pipeline/similarity_publish.py     similarity model generations

All files of a release go into a staging directory beside the site first. The server checks
that they arrived whole, then moves them into place one after the other, in the caller's
order (files that name other files go last). So a visitor never gets a partial file, and a
failed transfer never touches the live site. `publish_files` also skips files whose content
the server already has.

Settings (.env): SSH_HOST, SSH_USER, SSH_PORT (22), SSH_KEY (a path from the project root;
without it ssh picks one) and SSH_SITE_DIR, the web root as seen from the login directory
(public_html). The server needs a POSIX shell, tar and md5sum. The staging directory is made
in the parent of the web root, which must be writable and on the same disk. Connect once by
hand first: an unknown host key is refused. Check a server without changing anything on it:

    ./venv/bin/python pipeline/ssh_publish.py
"""
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import subprocess
import tarfile
import tempfile
import uuid

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
# A connection that stops answering is given up after a minute instead of blocking forever.
SSH_OPTIONS = ['-C', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=20',
               '-o', 'ServerAliveInterval=15', '-o', 'ServerAliveCountMax=4']
# State value of a staging directory that may still be on the server.
STAGED = 'staged'


class PublishError(Exception):
    """`output` is what the server had reported before it failed."""

    def __init__(self, message, output=''):
        super().__init__(message)
        self.output = output


class ConnectionLost(PublishError):
    """No answer from the server. What it was doing may have gone on without us."""


class Server:
    """The site's directory on the web server.

    `command` runs the shell script given to it as one more argument, in the login directory.
    Files are named by site path (`data/events.day0.json`).
    """

    def __init__(self, command, site_dir='public_html'):
        self.command = list(command)
        self.site = PurePosixPath(site_dir)

    def run(self, script, send=None):
        """Run a script on the server and return what it printed. `send(stream)` writes its input."""
        with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
            process = subprocess.Popen([*self.command, f'exec sh -c {shlex.quote(script)}'], stdout=out, stderr=err,
                                       stdin=subprocess.PIPE if send else subprocess.DEVNULL)
            cut_off = False
            try:
                if send:
                    try:
                        with process.stdin as stream:
                            send(stream)
                    except BrokenPipeError:
                        cut_off = True  # the server stopped reading; its own message says why
                process.wait()
            except BaseException:
                process.kill()
                process.wait()
                raise
            out.seek(0)
            err.seek(0)
            output, problem = out.read().decode(errors='replace'), err.read().decode(errors='replace').strip()
        if process.returncode or cut_off:
            kind = ConnectionLost if process.returncode == 255 else PublishError
            raise kind(problem[-800:] or output.strip()[-800:] or f'exit code {process.returncode}', output)
        return output

    def _script(self, body, stage=None):
        settings = [f'site={shlex.quote(str(self.site))}']
        if stage:
            settings.append(f'stage={shlex.quote(str(self._stage_path(stage)))}')
        return '\n'.join(['set -e', 'umask 022', *settings,
                          '[ -d "$site" ] || { echo "$site: no such directory on the server" >&2; exit 1; }', body])

    def new_stage(self):
        return f'.{self.site.name}-publish-{uuid.uuid4().hex[:12]}'

    def _stage_path(self, stage):
        if not re.fullmatch(re.escape(f'.{self.site.name}-publish-') + '[0-9a-f]{12}', stage):
            raise PublishError(f'{stage!r} is not a staging directory')
        return self.site.parent / stage

    def stage(self, stage, files):
        """Send [(site path, Path or bytes, MD5)] to the staging directory and check what arrived."""
        for path, *_ in files:
            if path != str(PurePosixPath(path)) or path.startswith('/') or '..' in path.split('/') \
                    or re.search(r'[\\\x00-\x1f]', path):
                raise PublishError(f'{path!r} is not a site path')

        def send(stream):
            # Python's tar writer leaves out what macOS tar would add (._ files, owners).
            with tarfile.open(fileobj=stream, mode='w|') as archive:
                def add(name, source, size):
                    entry = tarfile.TarInfo(name)
                    entry.size, entry.mode = size, 0o644
                    archive.addfile(entry, source)
                for name, lines in [('sums', [f'{digest}  {path}' for path, _, digest in files]),
                                    ('order', [path for path, *_ in files])]:
                    data = ''.join(f'{line}\n' for line in lines).encode()
                    add(name, io.BytesIO(data), len(data))
                for path, source, _ in files:
                    if isinstance(source, bytes):
                        add(f'files/{path}', io.BytesIO(source), len(source))
                    else:
                        with open(source, 'rb') as local:
                            add(f'files/{path}', local, os.fstat(local.fileno()).st_size)

        # -m: the files get the server's time, which it uses to tell browsers what changed.
        self.run(self._script('mkdir -m 700 "$stage"\ncd "$stage"\ntar -xmf -\ncd files\n'
                              'md5sum -c --quiet ../sums >&2', stage), send)

    def switch(self, stage):
        """Move the staged files into place, in order. Returns the site paths that are live now;
        after a failure they are in the error's `output`, one a line.

        The script has everything it needs on the server, so once it has started it also
        finishes when the connection is lost.
        """
        return self.run(self._script('''trap '' HUP PIPE
site=$(cd "$site" && pwd)
stage=$(cd "$stage" && pwd)
cd "$stage/files"
find . -type d | while IFS= read -r directory; do mkdir -p "$site/$directory"; done
while IFS= read -r path; do
    if [ -d "$site/$path" ]; then echo "$path is a directory on the server" >&2; exit 1; fi
    mv -f -- "$path" "$site/$path"
    echo "$path" || :
done < ../order
cd "$site"
rm -rf "$stage"''', stage)).splitlines()

    def discard(self, stage):
        """Delete a staging directory. False if that did not work."""
        try:
            self.run(self._script('rm -rf "$stage"', stage))
        except PublishError:
            return False
        return True

    def put(self, files):
        """Replace files, given as [(site path, bytes or Path)], without a state."""
        stage = self.new_stage()
        try:
            self.stage(stage, [(path, source, file_hash(source)) for path, source in files])
            self.switch(stage)
        except ConnectionLost:
            raise  # the switch may still be running
        except PublishError:
            self.discard(stage)
            raise

    def names(self, directory):
        """The files and directories in a directory of the site."""
        return self.run(self._script(f'cd "$site"/{shlex.quote(directory)}\nls -1A')).splitlines()

    def delete(self, paths):
        """Delete files of the site."""
        self.run(self._script('cd "$site"\nrm -f -- ' + ' '.join(map(shlex.quote, paths))))


def connect():
    """The server named in .env. Nothing is sent before the first use."""
    load_dotenv(ROOT / '.env')
    host, user = os.getenv('SSH_HOST'), os.getenv('SSH_USER')
    if not host or not user:
        raise PublishError('No server to publish to: set SSH_HOST and SSH_USER in .env')
    command = ['ssh', *SSH_OPTIONS, '-p', os.getenv('SSH_PORT') or '22']
    if os.getenv('SSH_KEY'):
        command += ['-i', str(ROOT / os.getenv('SSH_KEY'))]
    return Server([*command, f'{user}@{host}'], os.getenv('SSH_SITE_DIR') or 'public_html')


def file_hash(source):
    """MD5 of a file's contents (or of bytes), the format of scripts/upload_state.json."""
    if isinstance(source, bytes):
        return hashlib.md5(source).hexdigest()
    with open(source, 'rb') as stream:
        return hashlib.file_digest(stream, 'md5').hexdigest()


class UploadState:
    """{site path: content hash} of what the server holds, kept in one JSON file.

    The uploaders share it, so none of them skips a file that another one has since replaced.
    """

    def __init__(self, path):
        self.path = Path(path)
        try:
            self.files = json.loads(self.path.read_text())
        except (OSError, ValueError):
            self.files = {}

    def save(self):
        temporary = self.path.with_name(f'.{self.path.name}.{uuid.uuid4().hex}')
        temporary.write_text(json.dumps(self.files, indent=2, sort_keys=True))
        temporary.replace(self.path)


def publish_files(server, files, state, *, force=False, log=print):
    """Upload the changed files of one release, then make them live in list order.

    files: [(site path, local path)]. Put a file that names other files after them.
    Returns (uploaded, skipped). The first failure is raised and stops everything; before
    the switch it leaves the live site as it was. `state` follows what the server holds, so
    a retry sends exactly what is missing.
    """
    # Staging directories that a killed or disconnected publish left behind.
    for stage in [name for name, value in state.files.items() if value == STAGED]:
        if server.discard(stage):
            del state.files[stage]

    changed = []
    for path, local in files:
        content = file_hash(local)
        if force or state.files.get(path) != content:
            changed.append((path, local, content))
    skipped = len(files) - len(changed)
    if not changed:
        state.save()
        return 0, skipped

    for path, *_ in changed:
        log(f"  - {path} ({'modified' if path in state.files else 'new'})")
    stage = server.new_stage()
    state.files[stage] = STAGED
    state.save()
    switching = False
    try:
        log(f'  Sending {len(changed)} file(s)')
        server.stage(stage, changed)
        # From here the live files change. Forget their old hashes first: if the
        # connection is lost during the switch, nobody knows which version is live.
        for path, *_ in changed:
            state.files.pop(path, None)
        state.save()
        log(f'  Making {len(changed)} file(s) live')
        switching, live = True, []
        try:
            live = server.switch(stage)
        except PublishError as error:
            live = error.output.splitlines()
            raise
        finally:
            content_of = {path: content for path, _, content in changed}
            state.files.update({path: content_of[path] for path in live if path in content_of})
        del state.files[stage]  # the switch removed it
    except BaseException as error:
        # A switch that did not report its own end may still be running on the server and
        # need its files. The next publish removes that directory.
        if (not switching or type(error) is PublishError) and server.discard(stage):
            state.files.pop(stage, None)
        raise
    finally:
        state.save()
    return len(changed), skipped


def main():
    try:
        server = connect()
        print(server.run(server._script('''for tool in tar md5sum find mv; do
    command -v $tool > /dev/null || { echo "$tool is missing on the server" >&2; exit 1; }
done
for directory in "$site" "$site/.."; do
    [ -w "$directory" ] || { echo "no permission to write in $directory" >&2; exit 1; }
done
echo "Ready: $(cd "$site" && pwd) has $(ls -1A "$site" | wc -l) entries"''')).strip())
    except PublishError as error:
        print(f'{type(error).__name__}: {error}')
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
