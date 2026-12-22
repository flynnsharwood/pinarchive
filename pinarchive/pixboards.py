import shlex
import subprocess

from .config import expand


def generate_html(command):
    subprocess.run(
        [expand(arg) for arg in shlex.split(command)],
        check=True,
    )
