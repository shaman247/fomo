"""
Upload Script

Builds the project and uploads dist/ to the web root of the server over SSH.

Smart Upload:
- Runs `npm run build` automatically before uploading
- Tracks file content hashes in upload_state.json, shared with pipeline/uploader.py
- Only uploads files whose content has changed since the last upload
- Uploads everything beside the site first, checks it there, then moves it all into place
  (pipeline/ssh_publish.py), so a failed upload leaves the live site as it was
- Refuses to run while a pipeline or another upload is running (agent_run.singleton)
- Use --force to upload all files regardless of state
- Use --skip-build to skip the build step
- Gates a changed app bundle (app.*.js or index.html differs from the last
  upload) on `npm test` + scripts/frontend_smoke.py; data-only uploads skip it.
  --skip-frontend-checks overrides the gate.

The similarity model (dist/data/similarity/) is never uploaded here: a new
generation goes live only through the gated `pipeline/similarity_publish.py`.

Configuration (.env): SSH_HOST, SSH_USER, SSH_PORT, SSH_KEY and SSH_SITE_DIR, see
pipeline/ssh_publish.py, which also checks the connection when run by itself.

Usage:
    python upload_public_html.py                # Build + upload changed files
    python upload_public_html.py --force        # Build + upload all files
    python upload_public_html.py --skip-build   # Upload only (no build)
    python upload_public_html.py --skip-frontend-checks  # Upload a changed bundle untested
"""

import os
import subprocess
import sys
from pathlib import Path
from dotenv import load_dotenv


# Get the directory where this script is located
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(SCRIPT_DIR)
sys.path.insert(0, os.path.join(PROJECT_ROOT, 'pipeline'))

import agent_run
import ssh_publish
import uploader

# Published only by pipeline/similarity_publish.py, after its release gates pass.
GATED_DIRS = ('data/similarity',)


# Never published, even if a stale dist/ still holds them: agent notes, READMEs, Finder metadata.
def is_local_only(path):
    return path.name.endswith('.md') or path.name == '.DS_Store'


def site_files(local_dir, directory='', exclude=()):
    """[(site path, local path)] of everything under local_dir, in the order it goes live.
    `directory` is where local_dir belongs on the site.

    Nested assets come before the files that point at them: a directory's own files follow
    its subdirectories, and in data/ the manifests follow the files they list (the
    background refresh and the query gateway read them to decide what changed). Skips
    symlinked directories (dev mode artifacts) and the `exclude` directories.
    """
    local_path = Path(local_dir)
    excluded = {Path(path).resolve() for path in exclude}
    if local_path.is_symlink() or local_path.resolve() in excluded:
        return []
    items = sorted(local_path.iterdir())
    prefix = f'{directory}/' if directory else ''
    found = []
    for item in items:
        if item.is_dir() and not item.is_symlink():
            found += site_files(item, prefix + item.name, exclude)
    files = [item for item in items if item.is_file() and not is_local_only(item)]
    pointers = uploader.DATA_POINTERS
    files.sort(key=lambda item: pointers.index(item.name) if item.name in pointers else -1)
    return found + [(prefix + item.name, item) for item in files]


def run_build():
    """Run npm run build and return True if successful."""
    project_root = os.path.join(SCRIPT_DIR, '..')
    print("Running npm run build...")
    result = subprocess.run(
        ['npm', 'run', 'build'],
        cwd=project_root,
    )
    if result.returncode != 0:
        print("Build failed!")
        return False
    print("Build succeeded.\n")
    return True


def bundle_changed(local_dir, previous_state):
    """True when the app bundle (app.*.js or index.html) differs from the last upload.

    Bundle filenames are content-hashed, so a new app.<hash>.js name means new
    code; index.html covers markup and the bundle reference. Data, images and
    other assets don't count — daily data uploads stay fast.
    """
    local_path = Path(local_dir)
    local_bundles = {p.name for p in local_path.glob('app.*.js')}
    uploaded_bundles = {k for k in previous_state if k.startswith('app.') and k.endswith('.js') and '/' not in k}
    if local_bundles != uploaded_bundles:
        return True
    index = local_path / 'index.html'
    return index.exists() and previous_state.get('index.html') != ssh_publish.file_hash(index)


def run_frontend_checks(local_dir):
    """Run the JS unit tests and the browser smoke matrix; True if both pass."""
    venv_python = os.path.join(PROJECT_ROOT, 'venv', 'bin', 'python')
    python = venv_python if os.path.exists(venv_python) else sys.executable
    checks = [
        ('JS unit tests', ['npm', 'test', '--silent']),
        ('browser smoke matrix', [python, os.path.join(SCRIPT_DIR, 'frontend_smoke.py'), '--dist', local_dir]),
    ]
    for label, command in checks:
        print(f"Frontend gate: {label}...")
        if subprocess.run(command, cwd=PROJECT_ROOT).returncode != 0:
            print(f"\nFrontend gate FAILED ({label}); nothing uploaded.")
            print("Fix it, or re-run with --skip-frontend-checks to upload anyway.")
            return False
        print()
    print("Frontend gate passed.\n")
    return True


def data_is_older(local_dir):
    """True when dist/ holds another export than src/data, which --skip-build allows."""
    built, exported = Path(local_dir) / 'data/manifest.json', Path(PROJECT_ROOT) / 'src/data/manifest.json'
    return built.exists() and exported.exists() and built.read_bytes() != exported.read_bytes()


def main(**options):
    """Build and publish while no pipeline run or other upload is active."""
    try:
        with agent_run.singleton():
            return publish_site(**options)
    except RuntimeError as e:
        print(f"\nNot uploaded: {e}")
        return False


def publish_site(force=False, skip_build=False, skip_frontend_checks=False, allow_event_drop=False):
    """
    Build the project and upload dist/ contents to the server.

    Args:
        force: If True, upload all files regardless of modification time
        skip_build: If True, skip the build step
        skip_frontend_checks: If True, upload a changed bundle without the test gate
        allow_event_drop: If True, publish an export that lost many events

    Returns:
        bool: True if upload was successful, False otherwise
    """
    load_dotenv()  # FOMO_CITY decides what is built

    if not skip_build:
        if not run_build():
            return False

    local_dir = os.path.join(PROJECT_ROOT, 'dist')
    if not os.path.isdir(local_dir):
        print("Error: dist/ directory does not exist.")
        print("Hint: Run 'npm run build' first to generate the dist/ directory.")
        return False

    data_dir = os.path.join(local_dir, 'data')
    excluded = [os.path.join(local_dir, gated) for gated in GATED_DIRS]
    has_data = os.path.exists(os.path.join(data_dir, 'manifest.json'))
    if data_is_older(local_dir):
        print("dist/ holds a different export than src/data; leaving the live data files alone (build to publish them)")
        excluded.append(data_dir)
        has_data = False
    if has_data:
        problem = uploader.event_drop_problem(data_dir)
        if problem and not allow_event_drop:
            print(f"\nNot uploaded: {problem}.")
            print("Find out why. If the drop is right, publish it with --allow-event-drop.")
            return False

    state = uploader.upload_state()
    new_bundle = bundle_changed(local_dir, state.files)
    if new_bundle:
        if skip_frontend_checks:
            print("App bundle changed; frontend gate SKIPPED (--skip-frontend-checks)\n")
        elif not run_frontend_checks(local_dir):
            return False
    else:
        print("App bundle unchanged since last upload; frontend gate not needed")

    if force:
        print("Force mode: uploading all files")
    elif state.files:
        print(f"Found previous upload state with {len(state.files)} files tracked")
    else:
        print("No previous upload state found, will upload all files")

    try:
        files = site_files(local_dir, exclude=excluded)
        print(f"\nUploading files from: {local_dir}")
        uploaded_count, skipped_count = ssh_publish.publish_files(ssh_publish.connect(), files, state, force=force)

        print(f"\nUploaded {uploaded_count} files, skipped {skipped_count} unchanged files ({len(files)} total)")
        print("Similarity model not uploaded; publish it with pipeline/similarity_publish.py")

        # Forget files that dist/ no longer has, except in the directories left out above:
        # bundle_changed() reads the app.*.js names from here.
        kept = tuple(f"{Path(path).relative_to(local_dir)}/" for path in excluded)
        listed = {path for path, _ in files}
        state.files = {path: value for path, value in state.files.items()
                       if path in listed or path.startswith(kept) or value == ssh_publish.STAGED}
        state.save()
        if has_data:
            uploader.record_published(data_dir)

        if new_bundle:
            bundle_hash = next((p.name[4:-3] for p in Path(local_dir).glob('app.*.js')), '')
            print("\nNew app bundle is live. Tomorrow, review what real devices report from it:")
            print(f"  ./venv/bin/python scripts/client_errors.py --days 1 --bundle {bundle_hash}")
        return True

    except Exception as e:
        print(f"\nUpload failed: {type(e).__name__}: {e}")
        return False


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(
        description="Build project and upload dist/ to the server (smart upload - only changed files)"
    )
    parser.add_argument(
        '--force', '-f',
        action='store_true',
        help='Force upload all files, ignoring content hashes'
    )
    parser.add_argument(
        '--skip-build',
        action='store_true',
        help='Skip the build step (upload existing dist/ as-is)'
    )
    parser.add_argument(
        '--skip-frontend-checks',
        action='store_true',
        help='Upload a changed app bundle without running npm test + the browser smoke matrix'
    )
    parser.add_argument(
        '--allow-event-drop',
        action='store_true',
        help='Publish an export that lost more events than expected (see uploader.event_drop_problem)'
    )

    args = parser.parse_args()

    success = main(force=args.force, skip_build=args.skip_build, skip_frontend_checks=args.skip_frontend_checks,
                   allow_event_drop=args.allow_event_drop)
    sys.exit(0 if success else 1)
