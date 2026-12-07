"""Pulley tests: versions, manifests, and the command line against local and HTTP registries.

Run with `python -m unittest discover tests`. Set FLYWHEEL to a flywheel executable to also
compile and run programs that import the installed packages.
"""

from __future__ import annotations

import io
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from distrobase import Registry as MockRegistry  # noqa: E402
from pulley import manifest as manifests  # noqa: E402
from pulley.config import PulleyError  # noqa: E402
from pulley.versions import Constraint, Version, best, sbv  # noqa: E402

FLYWHEEL = os.environ.get("FLYWHEEL") or shutil.which("flywheel")
SOURCE = str(Path(__file__).resolve().parent.parent)


class VersionTests(unittest.TestCase):
    def allowed(self, constraint, versions):
        return [v for v in versions if Constraint(constraint).allows(v)]

    def test_constraints(self):
        self.assertEqual(self.allowed("^1.2", ["1.1", "1.2", "1.9.9", "2.0"]), ["1.2", "1.9.9"])
        self.assertEqual(self.allowed("^0.2.3", ["0.2.3", "0.2.9", "0.3"]), ["0.2.3", "0.2.9"])
        self.assertEqual(self.allowed("~1.2.3", ["1.2.2", "1.2.9", "1.3"]), ["1.2.9"])
        self.assertEqual(self.allowed(">= 1.0, <2", ["0.9", "1.5", "2.0"]), ["1.5"])
        self.assertEqual(self.allowed("1.2.*", ["1.2.5", "1.3"]), ["1.2.5"])
        self.assertEqual(self.allowed("*", ["1.0", "2.0-rc1"]), ["1.0"])
        self.assertEqual(self.allowed("=2.0-rc1", ["2.0-rc1", "2.0"]), ["2.0-rc1"])
        self.assertEqual(self.allowed("nightly", ["nightly", "1.0"]), ["nightly"])
        self.assertEqual(self.allowed("!=1.1", ["1.0", "1.1"]), ["1.0"])

    def test_ordering(self):
        self.assertEqual(best(["1.0", "1.10", "1.9"], [Constraint("^1")]), "1.10")
        ordered = sorted(["1.0-beta.10", "1.0", "1.0-beta.2", "1.0-alpha"], key=Version.parse)
        self.assertEqual(ordered, ["1.0-alpha", "1.0-beta.2", "1.0-beta.10", "1.0"])
        self.assertEqual(Version.parse("1.2"), Version.parse("1.2.0"))

    def test_sbv(self):
        self.assertEqual([sbv(v) for v in ("alpha-4", "1.4", "Beta-2", "0.3", "0-1", "5.1", "epsilon-9")],
                         ["alpha-4", "alpha-4", "beta-2", "0-3", "0-1", "epsilon-1", "epsilon-9"])
        for bad in ("1.0.0", "6.1", "1.0", "alpha-0", "alpha", "zeta-1", "01.2", "1.02", "nightly", "1"):
            self.assertIsNone(sbv(bad), bad)
        self.assertEqual(Version.parse("alpha-4"), Version.parse("1.4"))
        self.assertLess(Version.parse("alpha-10"), Version.parse("beta-1"))
        self.assertEqual(self.allowed("^alpha-2", ["alpha-1", "alpha-2", "alpha-9", "beta-1"]), ["alpha-2", "alpha-9"])
        self.assertEqual(self.allowed("~alpha-2", ["alpha-2", "alpha-3"]), ["alpha-2"])
        self.assertEqual(self.allowed(">=alpha-2, <gamma-1", ["alpha-1", "1.3", "beta-7", "gamma-1"]), ["1.3", "beta-7"])
        self.assertEqual(self.allowed("1.4", ["alpha-4", "alpha-5"]), ["alpha-4"])
        self.assertEqual(best(["alpha-3", "beta-1", "alpha-12"], [Constraint("^alpha-1")]), "alpha-12")


class ProgressTests(unittest.TestCase):
    class Terminal(io.StringIO):
        def isatty(self):
            return True

    def test_status_line(self):
        from pulley.progress import Progress, size
        self.assertEqual([size(512), size(12_595), size(4 << 20)], ["512 B", "12.3 KB", "4.0 MB"])
        quiet = Progress(io.StringIO())
        quiet.enable()
        quiet.status("resolving")
        self.assertEqual(quiet.stream.getvalue(), "")
        terminal = Progress(self.Terminal())
        terminal.enable()
        terminal.status("downloading acme.geo=1.0.0")
        terminal.transfer(512, 1024)
        terminal._draw()
        terminal.clear()
        out = terminal.stream.getvalue()
        self.assertIn("downloading acme.geo=1.0.0  512 B / 1.0 KB (50%)", out)
        self.assertTrue(out.endswith("\r\033[K"))  # erased at the end


class ManifestTests(unittest.TestCase):
    def test_addresses(self):
        self.assertEqual(manifests.parse_address("a.b"), ("a", "b", None, "*"))
        self.assertEqual(manifests.parse_address("a.b=^1.2"), ("a", "b", None, "^1.2"))
        self.assertEqual(manifests.parse_address("a.b@example.org=>=1, <2"), ("a", "b", "example.org", ">=1, <2"))
        self.assertEqual(manifests.parse_address("a.b#/srv/reg=1.0"), ("a", "b", "#/srv/reg", "1.0"))
        self.assertEqual(manifests.parse_address("A.B ~2"), ("a", "b", None, "~2"))
        # Without an author, a package is polymorphia's.
        self.assertEqual(manifests.parse_address("driveshaft"), ("polymorphia", "driveshaft", None, "*"))
        self.assertEqual(manifests.parse_address("driveshaft@wednesware.org=^1"),
                         ("polymorphia", "driveshaft", "wednesware.org", "^1"))
        for bad in ("no/author", "a.b=^^", "a.B c=1"):
            with self.assertRaises(PulleyError):
                manifests.parse_address(bad)

    def test_editing_keeps_comments(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "pulley.toml"
            path.write_text('# top\n[package]\nname = "x"\n\n[dependencies]\n# keep me\nold = "a.old=1"\n\n[scripts]\n')
            manifests.set_value(path, "dependencies", "new", '"a.new=^2"')
            manifests.set_value(path, "dependencies", "old", '"a.old=^1"')
            manifests.set_value(path, "dev-dependencies", "t", '"a.t"')
            self.assertTrue(manifests.remove_value(path, "dependencies", "missing") is False)
            text = path.read_text()
            self.assertIn('# keep me\nold = "a.old=^1"\nnew = "a.new=^2"\n\n[scripts]', text)
            m = manifests.load(Path(directory))
            self.assertEqual(sorted(m.dependencies), ["new", "old"])
            self.assertEqual(list(m.dev_dependencies), ["t"])
            self.assertFalse(m.unlisted)

    def test_unlisted(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "pulley.toml"
            path.write_text('[package]\nname = "x"\nunlisted = true\n')
            self.assertTrue(manifests.load(Path(directory)).unlisted)
            path.write_text('[package]\nname = "x"\nunlisted = "yes"\n')
            with self.assertRaises(PulleyError):
                manifests.load(Path(directory))


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="pulley-test-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.env = dict(os.environ, PULLEY_CONFIG_DIR=str(self.root / "config"),
                        PULLEY_CACHE_DIR=str(self.root / "cache"), NO_COLOR="1",
                        FLYWHEEL_HOME=str(self.root / "flywheel-home"),
                        PULLEY_DATA_DIR=str(self.root / "data"), PULLEY_BIN_DIR=str(self.root / "bin"),
                        PYTHONPATH=os.pathsep.join(filter(None, [SOURCE, os.environ.get("PYTHONPATH")])))
        if FLYWHEEL:
            self.env["PULLEY_FLYWHEEL"] = str(Path(FLYWHEEL).resolve())
        self.env["PYTHON_KEYRING_BACKEND"] = "keyring.backends.fail.Keyring"
        for variable in ("PULLEY_REGISTRY", "PULLEY_AUTH_USER", "PULLEY_AUTH_PASSWORD",
                         "DISTROBASE_AUTH_USER", "DISTROBASE_AUTH_PASSWORD"):
            self.env.pop(variable, None)
        self.local = "#" + str(self.root / "registry")

    def pulley(self, *args, cwd=None, check=True, input=None):
        result = subprocess.run([sys.executable, "-m", "pulley", *map(str, args)], cwd=cwd or self.root,
                                env=self.env, capture_output=True, text=True, input=input,
                                timeout=120)
        if check and result.returncode:
            self.fail(f"pulley {' '.join(map(str, args))} failed:\n{result.stdout}\n{result.stderr}")
        return result

    def package(self, name, version, source, deps=(), registry=None):
        directory = self.root / "work" / f"{name}-{version}"
        self.pulley("new", directory, "--author", "acme", "--name", name)
        manifest = directory / "pulley.toml"
        manifest.write_text(manifest.read_text().replace('version = "alpha-1"', f'version = "{version}"'))
        (directory / f"{name}.fw").write_text(source)
        self.depend(directory, *deps, install=False)
        self.pulley("publish", "--registry", registry or self.local, cwd=directory)
        return directory

    def depend(self, directory, *entries, dev=False, install=True, check=True):
        """Writes dependencies into a pulley.toml (as a person would), then pulls them.

        Each entry is "author.name[=constraint]", or (alias, toml value)."""
        path = Path(directory) / "pulley.toml"
        for entry in entries:
            alias, value = entry if isinstance(entry, tuple) else (
                entry.split("=", 1)[0].split(".", 1)[1].replace("-", "_"), f'"{entry}"')
            manifests.set_value(path, "dev-dependencies" if dev else "dependencies", alias, value)
        return self.pulley("pull", cwd=directory, check=check) if install else None

    def run_flywheel(self, program: Path) -> str:
        result = subprocess.run([FLYWHEEL, "--run", program], env=self.env, capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def publish_math(self, registry=None):
        for version in ("alpha-1", "alpha-2", "beta-1"):
            self.package("mathx", version, "function double_it(int n) returns int\n    return n * 2\nend\n"
                         f'function version returns string\n    return "{version}"\nend\n', registry=registry)
        self.package("geo", "alpha-1", "import mathx\nfunction area(int w, int h) returns int\n"
                     "    return mathx.double_it(w * h) // 2\nend\n", ["acme.mathx=~alpha-1"], registry=registry)

    def test_game_template(self):
        game = self.root / "orbit"
        result = self.pulley("new", game, "--author", "acme", "--game")
        self.assertIn("pulley run start", result.stdout + result.stderr)
        manifest = (game / "pulley.toml").read_text()
        self.assertIn('aperture = "polymorphia.aperture"\n', manifest)
        self.assertIn('start = "flywheel orbit.fw"', manifest)
        source = (game / "orbit.fw").read_text()
        self.assertIn("import aperture as ap", source)
        self.assertIn('"SCORE {score}"', source)
        self.assertTrue((game / "assets" / "README.md").is_file())
        # --template game on init, in an existing directory, keeps an existing main module.
        other = self.root / "kept"
        other.mkdir()
        (other / "kept.fw").write_text("print 1\n")
        self.pulley("init", "--author", "acme", "--template", "game", cwd=other)
        self.assertEqual((other / "kept.fw").read_text(), "print 1\n")
        self.assertIn("polymorphia.aperture", (other / "pulley.toml").read_text())

    def test_local_registry_workflow(self):
        self.pulley("registry", self.local)
        self.publish_math()
        app = self.root / "app"
        self.pulley("new", app, "--author", "acme")
        pulled = self.depend(app, "acme.geo")
        # Downloads are reported; the status line stays off when output isn't a terminal.
        self.assertIn("downloaded acme.geo=alpha-1 (", pulled.stdout)
        self.assertIn("added mathx (acme.mathx=alpha-1)", pulled.stdout)
        self.assertNotIn("\r", pulled.stdout + pulled.stderr)
        lock = (app / "pulley.lock").read_text()
        self.assertIn('distribution = "acme.mathx"\nversion = "alpha-1"', lock)  # ~alpha-1 from geo
        self.assertTrue((app / ".flywheel-modules" / "geo" / "geo.fw").is_file())
        self.assertTrue((app / ".flywheel-modules" / "mathx" / ".pulley.json").is_file())

        # A requirement that conflicts with geo's is refused, and nothing changes.
        result = self.depend(app, "acme.mathx=^2", check=False)
        self.assertEqual(result.returncode, 1)
        self.assertIn("no version of acme.mathx", result.stderr)
        self.assertIn("~alpha-1 (by acme.geo=alpha-1)", result.stderr)
        self.assertEqual((app / "pulley.lock").read_text(), lock)
        manifests.remove_value(app / "pulley.toml", "dependencies", "mathx")

        tree = self.pulley("list", "--tree", cwd=app).stdout
        self.assertIn("geo acme.geo=alpha-1", tree)
        self.assertIn("└── mathx acme.mathx=alpha-1", tree)
        outdated = self.pulley("outdated", cwd=app).stdout
        self.assertIn("beta-1", outdated)

        # Path, git, and dev dependencies.
        helpers = self.root / "helpers"
        helpers.mkdir()
        (helpers / "pulley.toml").write_text('[package]\nname = "helpers"\n')
        (helpers / "helpers.fw").write_text('function hi returns string\n    return "hi"\nend\n')
        repo = self.root / "gitpkg"
        repo.mkdir()
        (repo / "pulley.toml").write_text('[package]\nname = "gitpkg"\n')
        (repo / "gitpkg.fw").write_text('function tag returns string\n    return "git"\nend\n')
        git = ["git", "-c", "user.email=t@t", "-c", "user.name=t"]
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
        subprocess.run(["git", "add", "."], cwd=repo, check=True)
        subprocess.run([*git, "commit", "-qm", "one"], cwd=repo, check=True)
        subprocess.run(["git", "tag", "v1"], cwd=repo, check=True)
        self.depend(app, ("helpers", '{ path = "../helpers" }'))
        self.depend(app, ("gitpkg", '{ git = "%s", rev = "v1" }' % repo.as_posix()))
        self.depend(app, ("mtest", '"acme.mathx=^alpha-1"'), dev=True)
        self.assertEqual((app / ".flywheel-modules" / "helpers.link").read_text().strip(), str(helpers.resolve()))
        self.assertIn("commit = ", (app / "pulley.lock").read_text())
        self.pulley("pull", "--production", cwd=app)
        self.assertFalse((app / ".flywheel-modules" / "mtest").exists())
        self.pulley("pull", cwd=app)
        self.assertTrue((app / ".flywheel-modules" / "mtest").exists())
        self.pulley("pull", "--frozen", cwd=app)

        if FLYWHEEL:
            program = app / "app.fw"
            program.write_text("import geo\nimport mathx\nimport helpers\nimport gitpkg\n"
                               "print geo.area(3, 4), mathx.version(), helpers.hi(), gitpkg.tag()\n")
            self.assertEqual(self.run_flywheel(program), "12 alpha-1 hi git\n")

        # Removing a dependency removes what only it needed.
        self.pulley("remove", "geo", "helpers", "gitpkg", "mtest", cwd=app)
        self.assertEqual(sorted(p.name for p in (app / ".flywheel-modules").iterdir()), [])

    def test_lock_and_checksums(self):
        self.pulley("registry", self.local)
        self.publish_math()
        app = self.root / "app"
        self.pulley("new", app, "--author", "acme")
        self.depend(app, "acme.mathx=^alpha-1")
        self.assertIn('version = "alpha-2"', (app / "pulley.lock").read_text())
        # A newer compatible release does not move a locked project until `update`.
        self.package("mathx", "alpha-3", "function version returns string\n    return \"alpha-3\"\nend\n")
        self.pulley("pull", cwd=app)
        self.assertIn('version = "alpha-2"', (app / "pulley.lock").read_text())
        self.assertIn("alpha-2 -> alpha-3", self.pulley("update", cwd=app).stdout)
        # A release whose contents changed after locking is refused.
        archive = self.root / "registry" / "dstbs" / "acme" / "mathx" / "alpha-3.tar.gz"
        original = archive.read_bytes()
        archive.write_bytes(original + b"\0")
        shutil.rmtree(self.root / "cache")
        shutil.rmtree(app / ".flywheel-modules")
        result = self.pulley("pull", cwd=app, check=False)
        self.assertEqual(result.returncode, 1)
        self.assertIn("pulley.lock records", result.stderr)
        archive.write_bytes(original)
        self.pulley("pull", cwd=app)
        # --frozen refuses a manifest that the lock does not match.
        manifest = app / "pulley.toml"
        manifest.write_text(manifest.read_text().replace("[dependencies]", '[dependencies]\nextra = "acme.mathx=^alpha-1"'))
        result = self.pulley("pull", "--frozen", cwd=app, check=False)
        self.assertIn("disagree", result.stderr)

    def tool(self, name, version, commands, deps=(), registry=None):
        """Publishes a package with [commands]: each runs a program that prints its arguments."""
        directory = self.root / "work" / f"{name}-{version}"
        self.pulley("new", directory, "--author", "acme", "--name", name)
        manifest = directory / "pulley.toml"
        text = manifest.read_text().replace('version = "alpha-1"', f'version = "{version}"')
        manifest.write_text(text + "\n[commands]\n" + "".join(f'{c} = "bin/cli_{c}.fw"\n' for c in commands))
        (directory / f"{name}.fw").write_text(f'function version returns string\n    return "{version}"\nend\n')
        (directory / "bin").mkdir()
        for c in commands:
            (directory / "bin" / f"cli_{c}.fw").write_text(
                f"import {name}\nimport mathx\nimport os\n"
                f'print "{c} " + {name}.version() + " " + mathx.version() + " " + ",".join(os.args())\n'
                "return os.args().length\n")
        self.depend(directory, *deps, install=False)
        self.pulley("publish", "--registry", registry or self.local, cwd=directory)
        return directory

    def launch(self, launcher: Path, *args, cwd=None):
        command = ["cmd", "/c", str(launcher), *args] if os.name == "nt" else [str(launcher), *args]
        return subprocess.run(command, env=self.env, capture_output=True, text=True, timeout=120, cwd=cwd or self.root)

    @unittest.skipUnless(FLYWHEEL, "needs flywheel")
    def test_installs_and_commands(self):
        self.pulley("registry", self.local)
        self.publish_math()
        self.tool("greet", "alpha-1", ["greet", "hi"], ["acme.mathx=~alpha-1"])
        exe = ".cmd" if os.name == "nt" else ""
        bin_dir, installs = self.root / "bin", self.root / "data" / "installs"

        # A user install: its own environment, with launchers for its commands.
        self.pulley("pull", "acme.greet", "-b")
        self.assertTrue((installs / "greet" / ".flywheel-modules" / "mathx" / "mathx.fw").is_file())
        self.assertIn('version = "alpha-1"', (installs / "greet" / "pulley.lock").read_text())
        result = self.launch(bin_dir / f"greet{exe}", "a", "b c")
        self.assertEqual(result.stdout, "greet alpha-1 alpha-1 a,b c\n", result.stderr)
        self.assertEqual(result.returncode, 2)
        self.assertIn("hi alpha-1", self.launch(bin_dir / f"hi{exe}").stdout)
        self.assertIn("greet acme.greet=alpha-1: greet, hi", self.pulley("list", "--user").stdout)

        # -b installs only the commands, and a project's requirements don't meet theirs.
        app = self.root / "app"
        self.pulley("new", app, "--author", "acme")
        self.depend(app, "acme.mathx=^2")
        self.assertIn('version = "alpha-1"', (installs / "greet" / "pulley.lock").read_text())
        self.assertFalse((self.root / "flywheel-home" / "modules").exists())
        # Inside a project, `pull author.name` doesn't touch its pulley.toml.
        before = (app / "pulley.toml").read_text()
        self.pulley("pull", "acme.greet", "-b", cwd=app)
        self.assertEqual((app / "pulley.toml").read_text(), before)

        # A package without commands has none to install with -b.
        result = self.pulley("pull", "acme.geo", "-b", check=False)
        self.assertEqual(result.returncode, 1)
        self.assertIn("has no commands", result.stderr)
        self.assertIn("pulley pull acme.geo", result.stderr)
        self.assertFalse((installs / "geo").exists())

        # Commands that belong to another install, or to no install, aren't overwritten.
        self.tool("salute", "alpha-1", ["hi"], ["acme.mathx=^alpha-1"])
        result = self.pulley("pull", "acme.salute", "-b", check=False)
        self.assertIn("already installed by greet", result.stderr)
        self.assertIn("greet", (bin_dir / f"hi{exe}").read_text())
        self.pulley("pull", "acme.salute", "-b", "--force")
        self.assertIn("hi alpha-1 alpha-2", self.launch(bin_dir / f"hi{exe}").stdout)
        self.assertNotIn("hi", self.pulley("list").stdout.split("greet acme.greet=alpha-1:")[1].split("\n")[0])
        (bin_dir / f"other{exe}").write_text("not pulley's")
        self.tool("other", "alpha-1", ["other"], ["acme.mathx=^alpha-1"])
        self.assertIn("wasn't installed by Pulley", self.pulley("pull", "acme.other", "-b", check=False).stderr)
        self.assertEqual((bin_dir / f"other{exe}").read_text(), "not pulley's")

        # Updating an install moves it to the newest release.
        self.tool("greet", "alpha-2", ["greet"], ["acme.mathx=~alpha-1"])
        self.assertIn("greet: alpha-1 -> alpha-2", self.pulley("update", "--user", "greet").stdout)
        self.assertIn("greet alpha-2", self.launch(bin_dir / f"greet{exe}").stdout)

        # Uninstalling by a command name removes the install and only its own launchers.
        self.pulley("uninstall", "greet")
        self.assertFalse((bin_dir / f"greet{exe}").exists())
        self.assertTrue((bin_dir / f"hi{exe}").exists())
        self.assertFalse((installs / "greet").exists())
        self.pulley("uninstall", "acme.salute")
        self.assertFalse((bin_dir / f"hi{exe}").exists())

        # A system install: the Flywheel installation's bin, next to flywheel.
        home = self.root / "flywheel-home"
        self.pulley("pull", "--system", "acme.greet", "-b")
        self.assertIn("greet alpha-2", self.launch(home / "bin" / f"greet{exe}").stdout)
        self.assertTrue((home / "pulley" / "installs" / "greet" / "pulley.lock").is_file())
        self.assertIn("greet acme.greet=alpha-2: greet", self.pulley("list", "--system").stdout)
        self.pulley("uninstall", "--system", "greet")
        self.assertFalse((home / "bin" / f"greet{exe}").exists())

        # A path install copies the package, so it keeps working when the directory changes.
        source = self.root / "work" / "greet-alpha-2"
        self.pulley("pull", "--path", source, "-b")
        shutil.rmtree(source)
        self.assertIn("greet alpha-2", self.launch(bin_dir / f"greet{exe}").stdout)

    @unittest.skipUnless(FLYWHEEL, "needs flywheel")
    def test_libraries(self):
        self.pulley("registry", self.local)
        self.publish_math()
        self.tool("greet", "alpha-1", ["greet"], ["acme.mathx=~alpha-1"])
        exe = ".cmd" if os.name == "nt" else ""
        modules, installs = self.root / "flywheel-home" / "modules", self.root / "data" / "installs"
        program = self.root / "anywhere" / "prog.fw"
        program.parent.mkdir()
        program.write_text("import geo\nprint geo.area(3, 4)\n")

        # A library is importable by every program, with its own dependencies.
        result = self.pulley("pull", "acme.geo")
        self.assertIn("`import geo` for every program", result.stdout)
        self.assertEqual(Path((modules / "geo.link").read_text().strip()),
                         (installs / "geo" / ".flywheel-modules" / "geo").resolve())
        self.assertFalse((modules / "mathx.link").exists())  # geo's own, not everyone's
        self.assertEqual(self.run_flywheel(program), "12\n")
        self.assertIn("geo acme.geo=alpha-1: library", self.pulley("list", "--user").stdout)

        # A package with commands: without a terminal to ask, only the library (and a hint).
        result = self.pulley("pull", "acme.greet")
        self.assertIn("pulley pull acme.greet -b", result.stdout)
        self.assertTrue((modules / "greet.link").is_file())
        self.assertFalse((self.root / "bin" / f"greet{exe}").exists())
        # Pulling again with -b adds the commands and keeps the library; -y does both at once.
        self.pulley("pull", "acme.greet", "-b")
        self.assertTrue((modules / "greet.link").is_file())
        self.assertIn("greet alpha-1", self.launch(self.root / "bin" / f"greet{exe}").stdout)
        self.pulley("uninstall", "greet")
        self.assertFalse((modules / "greet.link").exists())
        self.pulley("pull", "acme.greet", "-y")
        self.assertTrue((modules / "greet.link").is_file())
        self.assertTrue((self.root / "bin" / f"greet{exe}").exists())

        # An import name that something else provides isn't taken over without --force.
        (modules / "taken.link").write_text(str(self.root) + "\n")
        result = self.pulley("pull", "acme.geo", "--as", "taken", check=False)
        self.assertIn("already provides `import taken`", result.stderr)
        self.assertFalse((installs / "taken").exists())

        # Updating keeps it a library; uninstalling removes the link.
        self.package("geo", "alpha-2", "import mathx\nfunction area(int w, int h) returns int\n"
                     "    return mathx.double_it(w * h)\nend\n", ["acme.mathx=~alpha-1"])
        self.assertIn("geo: alpha-1 -> alpha-2", self.pulley("update", "--user", "geo").stdout)
        self.assertEqual(self.run_flywheel(program), "24\n")
        self.pulley("uninstall", "geo")
        self.assertFalse((modules / "geo.link").exists())
        self.assertFalse((installs / "geo").exists())

    @unittest.skipUnless(FLYWHEEL, "needs flywheel")
    def test_project_commands(self):
        self.pulley("registry", self.local)
        self.publish_math()
        self.tool("greet", "alpha-1", ["greet"], ["acme.mathx=~alpha-1"])
        app = self.root / "app"
        self.pulley("new", app, "--author", "acme")
        self.depend(app, "acme.greet")
        self.assertTrue((app / ".flywheel-modules" / ".bin").is_dir())
        result = self.pulley("run", "greet", "x", cwd=app, check=False)
        self.assertEqual(result.stdout, "greet alpha-1 alpha-1 x\n", result.stderr)
        self.assertEqual(result.returncode, 1)
        # Scripts find the dependencies' commands on PATH.
        manifest = app / "pulley.toml"
        manifest.write_text(manifest.read_text().replace("[scripts]", "[scripts]\nsay = \"greet from-script\""))
        self.assertIn("greet alpha-1 alpha-1 from-script", self.pulley("run", "say", cwd=app, check=False).stdout)
        self.assertIn("greet: a command of a dependency", self.pulley("run", cwd=app).stdout)
        self.pulley("remove", "greet", cwd=app)
        self.assertFalse((app / ".flywheel-modules" / ".bin").exists())

    def test_command_checks(self):
        project = self.root / "pkg"
        self.pulley("new", project, "--author", "acme")
        manifest = project / "pulley.toml"
        text = manifest.read_text()
        manifest.write_text(text + '\n[commands]\npkg = "cli.fw"\n')
        self.assertIn("command 'pkg' runs cli.fw, which does not exist", self.pulley("pack", cwd=project, check=False).stderr)
        (project / "cli.fw").write_text("print 1\n")
        manifest.write_text(text.replace('main = "pkg.fw"', 'main = "pkg.fw"\nexclude = ["cli.fw"]')
                            + '\n[commands]\npkg = "cli.fw"\n')
        self.assertIn("which [package] exclude leaves out", self.pulley("pack", cwd=project, check=False).stderr)
        manifest.write_text(text + '\n[commands]\npkg = "../cli.fw"\n')
        self.assertIn("inside the package", self.pulley("pack", cwd=project, check=False).stderr)
        manifest.write_text(text + '\n[commands]\npkg = "cli.fw"\n')
        self.pulley("pack", cwd=project)
        self.depend(project, "acme.pkg=^alpha-1", install=False)
        self.assertIn("is this package itself", self.pulley("pack", cwd=project, check=False).stderr)

    def test_http_registry(self):
        for list_releases in (True, False):
            with self.subTest(list_releases=list_releases), MockRegistry(list_releases) as server:
                shutil.rmtree(self.root / "cache", ignore_errors=True)
                shutil.rmtree(self.root / "work", ignore_errors=True)
                shutil.rmtree(self.root / "app", ignore_errors=True)
                # Accounts and authentication.
                self.pulley("register", "acme", "--password-stdin", "--registry", server.address, input="s3cret\n")
                self.pulley("logout", "--registry", server.address)
                bad = self.pulley("login", "acme", "--password-stdin", "--registry", server.address,
                                  input="wrong\n", check=False)
                self.assertIn("incorrect username or password", bad.stderr)
                self.pulley("login", "acme", "--password-stdin", "--registry", server.address, input="s3cret\n")
                self.assertIn("acme @ " + server.address, self.pulley("whoami", "--registry", server.address).stdout)
                self.publish_math(registry=server.address)
                self.assertEqual(list(server.releases[("acme", "mathx")]), ["alpha-1", "alpha-2", "beta-1"])
                info = self.pulley("info", "acme.mathx", "--registry", server.address).stdout
                self.assertIn("SHA-256:", info)

                app = self.root / "app"
                self.pulley("new", app, "--author", "acme")
                manifest = app / "pulley.toml"
                manifest.write_text(manifest.read_text() + f'\n[registry]\ndefault = "{server.address}"\n')
                if list_releases:
                    self.depend(app, "acme.geo")
                    self.assertIn('version = "alpha-1"', (app / "pulley.lock").read_text())
                else:
                    # A registry that reports only `latest`: exact versions still resolve.
                    self.depend(app, "acme.geo=alpha-1", "acme.mathx=alpha-1")
                    result = self.depend(app, "acme.mathx=^alpha-2", check=False)
                    self.assertIn("Available: beta-1", result.stderr)
                self.assertTrue((app / ".flywheel-modules" / "mathx" / "mathx.fw").is_file())
                if FLYWHEEL:
                    program = app / "app.fw"
                    program.write_text("import geo\nprint geo.area(3, 4)\n")
                    self.assertEqual(self.run_flywheel(program), "12\n")
                # Publishing to another author is refused by the registry.
                other = self.root / "work" / "other"
                self.pulley("new", other, "--author", "someone")
                result = self.pulley("publish", "--registry", server.address, cwd=other, check=False)
                self.assertEqual(result.returncode, 1)

    def test_publish_checks_and_pack(self):
        project = self.root / "lib"
        self.pulley("new", project, "--author", "acme")
        (project / "notes.tmp").write_text("x")
        manifest = project / "pulley.toml"
        manifest.write_text(manifest.read_text().replace('main = "lib.fw"', 'main = "lib.fw"\nexclude = ["*.tmp"]'))
        dry = self.pulley("publish", "--dry-run", "--registry", self.local, cwd=project).stdout
        self.assertIn("lib.fw", dry)
        self.assertNotIn("notes.tmp", dry)
        self.assertFalse((self.root / "registry").exists())
        self.pulley("pack", "-o", self.root / "lib.tar.gz", cwd=project)
        self.assertTrue((self.root / "lib.tar.gz").is_file())
        (project / "lib.fw").unlink()
        result = self.pulley("publish", "--registry", self.local, cwd=project, check=False)
        self.assertIn("main module lib.fw does not exist", result.stderr)

    def test_publish_needs_sbv(self):
        project = self.root / "lib"
        self.pulley("new", project, "--author", "acme")
        manifest = project / "pulley.toml"
        text = manifest.read_text()
        self.assertIn('version = "alpha-1"', text)
        manifest.write_text(text.replace('version = "alpha-1"', 'version = "1.0.0"'))
        result = self.pulley("publish", "--registry", self.local, cwd=project, check=False)
        self.assertIn("is not a Stage-Based Version", result.stderr)
        # The numerical notation publishes in SBV notation, pulley.toml included.
        manifest.write_text(text.replace('version = "alpha-1"', 'version = "2.3"'))
        self.assertIn("version 2.3 publishes as beta-3", self.pulley("publish", "--registry", self.local, cwd=project).stdout)
        archive = self.root / "registry" / "dstbs" / "acme" / "lib" / "beta-3.tar.gz"
        with tarfile.open(archive) as tar:
            member = next(m for m in tar.getmembers() if m.name.endswith("pulley.toml"))
            self.assertIn('version = "beta-3"', tar.extractfile(member).read().decode())
        self.assertIn('version = "2.3"', manifest.read_text())  # the project's own file is untouched
        app = self.root / "app"
        self.pulley("new", app, "--author", "acme")
        self.pulley("registry", self.local, cwd=app)
        self.depend(app, ("lib", '"acme.lib=2.3"'))
        self.assertIn('version = "beta-3"', (app / "pulley.lock").read_text())

    def test_remove_keeps_shared_dependencies(self):
        self.pulley("registry", self.local)
        self.publish_math()
        app = self.root / "app"
        self.pulley("new", app, "--author", "acme")
        self.depend(app, "acme.geo", "acme.mathx=~alpha-1")
        self.pulley("remove", "geo", cwd=app)
        modules = app / ".flywheel-modules"
        self.assertFalse((modules / "geo").exists())
        self.assertTrue((modules / "mathx" / "mathx.fw").is_file())  # still a direct dependency
        self.assertNotIn("acme.geo", (app / "pulley.lock").read_text())
        result = self.pulley("remove", "nosuch", cwd=app, check=False)
        self.assertEqual(result.returncode, 1)
        self.assertIn("'nosuch' is not a dependency", result.stderr)

    def test_pull_prunes_hand_removed_dependencies(self):
        # A dependency deleted from pulley.toml by hand (not with `pulley remove`) is removed,
        # with its own dependencies, by the next pull; directories Pulley did not install stay.
        self.pulley("registry", self.local)
        self.publish_math()
        app = self.root / "app"
        self.pulley("new", app, "--author", "acme")
        self.depend(app, "acme.geo")
        modules = app / ".flywheel-modules"
        (modules / "mine").mkdir()
        (modules / "mine" / "mine.fw").write_text("print 1\n")
        manifests.remove_value(app / "pulley.toml", "dependencies", "geo")
        output = self.pulley("pull", cwd=app).stdout
        self.assertIn("removed geo", output)
        self.assertIn("removed mathx", output)
        self.assertFalse((modules / "geo").exists())
        self.assertFalse((modules / "mathx").exists())
        self.assertTrue((modules / "mine" / "mine.fw").is_file())
        lock = (app / "pulley.lock").read_text()
        self.assertNotIn("acme.geo", lock)
        self.assertNotIn("acme.mathx", lock)

    def test_update_named_package(self):
        self.pulley("registry", self.local)
        self.publish_math()
        self.package("textx", "alpha-1", 'function v returns string\n    return "alpha-1"\nend\n')
        app = self.root / "app"
        self.pulley("new", app, "--author", "acme")
        self.depend(app, "acme.mathx=^alpha-1", "acme.textx=^alpha-1")
        self.package("mathx", "alpha-3", 'function version returns string\n    return "alpha-3"\nend\n')
        self.package("textx", "alpha-2", 'function v returns string\n    return "alpha-2"\nend\n')
        output = self.pulley("update", "mathx", cwd=app).stdout
        self.assertIn("alpha-2 -> alpha-3", output)
        lock = (app / "pulley.lock").read_text()
        self.assertIn('distribution = "acme.mathx"\nversion = "alpha-3"', lock)
        self.assertIn('distribution = "acme.textx"\nversion = "alpha-1"', lock)  # not named, not moved
        result = self.pulley("update", "nosuch", cwd=app, check=False)
        self.assertIn("not installed: nosuch", result.stderr)

    def test_only_flywheel_packages_install(self):
        # A distribution without a pulley.toml (a Hydrogen one, say) is not a Flywheel package.
        archive = self.root / "registry" / "dstbs" / "acme" / "tool" / "alpha-1.tar.gz"
        archive.parent.mkdir(parents=True)
        with tarfile.open(archive, "w:gz") as tar:
            for path, data in ((".sourcepkg", b'{"command": "tool"}'), ("tool.py", b"print(1)\n")):
                info = tarfile.TarInfo(path)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        plain = self.root / "plain"
        plain.mkdir()
        (plain / "plain.fw").write_text('function hi returns string\n    return "hi"\nend\n')
        app = self.root / "app"
        self.pulley("new", app, "--author", "acme")
        manifest = app / "pulley.toml"
        before = manifest.read_text()
        for entry in (("tool", f'"acme.tool{self.local}"'), ("plain", '{ path = "../plain" }')):
            with self.subTest(entry=entry):
                result = self.depend(app, entry, check=False)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("is not a Flywheel package", result.stderr)
                manifest.write_text(before)
        self.assertFalse((app / ".flywheel-modules" / "tool").exists())
        self.assertFalse((app / ".flywheel-modules" / "plain.link").exists())
        result = self.pulley("pull", "-g", "acme.tool", "--registry", self.local, check=False)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("is not a Flywheel package", result.stderr)

    def test_unsafe_archives_are_refused(self):
        def publish_raw(name, add_members):
            archive = self.root / "registry" / "dstbs" / "acme" / name / "alpha-1.tar.gz"
            archive.parent.mkdir(parents=True)
            with tarfile.open(archive, "w:gz") as tar:
                add_members(tar)

        def regular(tar, path, data=b"x"):
            info = tarfile.TarInfo(path)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))

        def symlink(tar):
            regular(tar, "pkg/link.fw")
            info = tarfile.TarInfo("pkg/escape")
            info.type, info.linkname = tarfile.SYMTYPE, "/etc"
            tar.addfile(info)

        publish_raw("traversal", lambda tar: regular(tar, "../../outside.fw"))
        publish_raw("absolute", lambda tar: regular(tar, str(self.root / "absolute.fw")))
        publish_raw("symlink", symlink)
        app = self.root / "app"
        self.pulley("new", app, "--author", "acme")
        for name in ("traversal", "absolute", "symlink"):
            with self.subTest(name=name):
                result = self.pulley("pull", f"acme.{name}", "--registry", self.local, cwd=app, check=False)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("cannot extract", result.stderr)
                self.assertNotIn(name, (app / "pulley.toml").read_text())
        self.assertFalse((self.root / "outside.fw").exists())
        self.assertFalse((self.root.parent / "outside.fw").exists())
        self.assertFalse((self.root / "absolute.fw").exists())

    def test_credentials(self):
        with MockRegistry() as server:
            self.pulley("register", "acme", "--password-stdin", "--registry", server.address, input="s3cret\n")
            self.pulley("login", "acme", "--password-stdin", "--registry", server.address, input="s3cret\n")
            stored = self.root / "config" / "credentials.json"
            self.assertIn('"password": "s3cret"', stored.read_text())
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(stored.stat().st_mode), 0o600)
            # Environment variables take precedence (for CI).
            self.env.update(PULLEY_AUTH_USER="ci", PULLEY_AUTH_PASSWORD="token")
            self.assertIn("ci @ ", self.pulley("whoami", "--registry", server.address).stdout)
            del self.env["PULLEY_AUTH_USER"], self.env["PULLEY_AUTH_PASSWORD"]
            self.assertIn("acme @ ", self.pulley("whoami", "--registry", server.address).stdout)
            # Credentials are per registry.
            self.assertEqual(self.pulley("whoami", "--registry", "other.example", check=False).returncode, 1)
            self.pulley("logout", "--registry", server.address)
            self.assertNotIn("s3cret", stored.read_text())
            self.assertEqual(self.pulley("whoami", "--registry", server.address, check=False).returncode, 1)
            result = self.pulley("login", "acme", "--password-stdin", "--registry", self.local, check=False)
            self.assertIn("local registries need no login", result.stderr)

    def test_remembered_accounts(self):
        with MockRegistry() as server:
            registry = ("--registry", server.address)
            for user in ("acme", "bolt"):
                self.pulley("register", user, "--password-stdin", *registry, input=f"{user}-pw\n")
            stored = self.root / "config" / "credentials.json"
            # Without a terminal Pulley does not ask, so nothing is remembered.
            self.pulley("login", "acme", "--password-stdin", *registry, input="acme-pw\n")
            self.pulley("logout", *registry)
            self.assertNotIn("acme-pw", stored.read_text())
            self.assertEqual(self.pulley("login", "acme", *registry, check=False, input="").returncode, 1)
            # Remembered accounts log in again without a password, also after a logout.
            for user in ("acme", "bolt"):
                result = self.pulley("login", user, "--password-stdin", "--remember", *registry,
                                     input=f"{user}-pw\n")
                self.assertIn("remembered on this device", result.stdout)
            self.pulley("logout", *registry)
            result = self.pulley("login", "acme", *registry, input="")
            self.assertIn("remembered account", result.stdout)
            self.assertIn("acme @ ", self.pulley("whoami", *registry).stdout)
            self.assertIn("bolt-pw", stored.read_text())
            # memory lists the remembered accounts and marks the one logged in.
            listing = self.pulley("memory").stdout
            self.assertIn(f"acme @ {server.address} (logged in)", listing)
            self.assertIn(f"bolt @ {server.address}\n", listing)
            self.assertIn("acme @ ", self.pulley("memory", *registry).stdout)
            self.assertIn("no accounts are remembered for elsewhere",
                          self.pulley("memory", "--registry", "elsewhere").stdout)
            # A wrong remembered password falls back to asking.
            server.users["bolt"] = "changed"
            result = self.pulley("login", "bolt", *registry, check=False, input="")
            self.assertIn("no longer works", result.stderr)
            server.users["bolt"] = "bolt-pw"
            # forget forgets one account, and logs it out if it is logged in.
            self.assertIn("and logged out", self.pulley("forget", "acme", *registry).stdout)
            self.assertEqual(self.pulley("whoami", *registry, check=False).returncode, 1)
            self.assertNotIn("acme-pw", stored.read_text())
            self.assertEqual(self.pulley("forget", "acme", *registry, check=False).returncode, 1)
            self.pulley("login", "bolt", *registry, input="")
            # forgetall forgets every remembered account.
            self.assertIn("bolt @ ", self.pulley("forgetall").stdout)
            self.assertEqual(self.pulley("whoami", *registry, check=False).returncode, 1)
            self.assertNotIn("pw", stored.read_text())
            self.assertIn("no accounts are remembered", self.pulley("forgetall").stdout)
            self.assertIn("no accounts are remembered", self.pulley("memory").stdout)
            # register asks too; --no-remember forgets an account that is remembered.
            self.pulley("register", "cove", "--password-stdin", "--remember", *registry, input="cove-pw\n")
            self.pulley("logout", *registry)
            self.pulley("login", "cove", *registry, input="")
            result = self.pulley("login", "cove", "--password-stdin", "--no-remember", *registry,
                                 input="cove-pw\n")
            self.assertIn("no longer remembered", result.stdout)
            self.pulley("logout", *registry)
            self.assertEqual(self.pulley("login", "cove", *registry, check=False, input="").returncode, 1)
            self.assertNotIn("cove-pw", stored.read_text())
            self.pulley("login", "cove", "--password-stdin", "--remember", *registry, input="cove-pw\n")
            self.assertIn("now forgotten", self.pulley("login", "cove", "--no-remember", *registry, input="").stdout)
            self.pulley("logout", *registry)
            self.assertNotIn("cove-pw", stored.read_text())

    def test_run_and_cache(self):
        app = self.root / "app"
        self.pulley("new", app, "--author", "acme")
        manifest = app / "pulley.toml"
        script = f'{sys.executable} -c "import sys; print(*sys.argv[1:])"'
        text = manifest.read_text()
        manifest.write_text(text.replace("[scripts]", f"[scripts]\necho = '{script}'") if "[scripts]" in text
                            else text + f"\n[scripts]\necho = '{script}'\n")
        self.assertEqual(self.pulley("run", "echo", "a b", "c", cwd=app).stdout.splitlines()[-1], "a b c")
        result = self.pulley("run", "nosuch", cwd=app, check=False)
        self.assertIn("no script or dependency command 'nosuch'", result.stderr)

        self.pulley("registry", self.local)
        self.publish_math()
        self.depend(app, "acme.mathx=alpha-1")
        self.assertIn("1 release(s)", self.pulley("cache").stdout)
        self.pulley("cache", "clean")
        self.assertFalse((self.root / "cache").exists())
        # A clean cache does not stop installs: releases are fetched again.
        shutil.rmtree(app / ".flywheel-modules")
        self.pulley("pull", cwd=app)
        self.assertTrue((app / ".flywheel-modules" / "mathx" / "mathx.fw").is_file())

    def test_registry_selection(self):
        self.assertIn("wednesware.org", self.pulley("registry").stdout)
        self.pulley("registry", "example.org")
        self.assertIn("example.org", self.pulley("registry").stdout)
        self.env["PULLEY_REGISTRY"] = "env.example"
        self.assertIn("env.example", self.pulley("registry").stdout)
        del self.env["PULLEY_REGISTRY"]
        self.pulley("registry", "--reset")
        self.assertIn("wednesware.org", self.pulley("registry").stdout)
        self.assertIn("user installs:", self.pulley("where").stdout)


if __name__ == "__main__":
    unittest.main()
