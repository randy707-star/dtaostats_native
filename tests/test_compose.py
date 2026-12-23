"""The one-command start and its fake nodes, checked as files: no docker, no network.

  - docker-compose.yml passes every setting of tools/loop/config.py (DEFAULTS), then its six
    modelling choices (CHOICES), to the loop, in config.py's order, and nothing else;
  - every name there is a bare name (passed only when the shell sets it, so config.py's default
    applies otherwise) except OUT_DIR and BIN, which are ${NAME:-<the Dockerfile's ENV value>}: the
    image's own path when the shell leaves them unset or empty; and NODE_URL, the one line a reader
    changes for the node, ${NODE_URL:-<config.py's DEFAULT_NODE_URL, exactly>};
  - no host networking (no network_mode key at all): extra_hosts maps host.docker.internal, the
    default node's host, to the host's gateway; /data is the bind mount ./data beside the file, with
    no named volume, and the repository holds data/.gitkeep and ignores the rest of ./data;
  - the runtime image runs as uid 1000, gid 1000 (USER 1000:1000), made by a RUN that renames a
    user or group 1000 the base image may hold instead of adding it twice;
  - the file has only the top-level keys and the one service's keys this test knows, so env_file:,
    extends:, a merge key or any other key that could pass more variables is refused; and no other
    compose file sits next to it for docker compose to read instead or merge in;
  - both fake nodes (tools/drill/fake_node.py for the compose drill, tools/loop/fake_node.py for the
    loop tests) listen on 127.0.0.1 only, and refuse any other address in code and on the command line;
    the drill's node also takes --container (0.0.0.0, in its own container on the drill's internal
    network), refused in code and on the command line wherever the network has a default route.

PyYAML is not in the standard library, so the compose file's environment block and its keys are read
by the small strict readers below; when PyYAML is installed, its reading of the whole file must give
the same block and the same keys.

Run: python3 -I -B tests/test_compose.py (tests/run.sh runs it under unshare -rn).
"""
import contextlib
import fcntl
import importlib.util
import io
import os
import re
import shlex
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
import urllib.parse

TESTS = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(TESTS)
LOOP_DIR = os.path.join(REPO, "tools", "loop")
if LOOP_DIR not in sys.path:
    sys.path.insert(0, LOOP_DIR)
import config  # noqa: E402

COMPOSE = os.path.join(REPO, "docker-compose.yml")
DOCKERFILE = os.path.join(REPO, "Dockerfile")
SERVICE = "native"
IMAGE_PATHS = ("OUT_DIR", "BIN")  # the settings whose default comes from the image, not config.py
NODE = "NODE_URL"  # written out with config.py's default, so the port is in one place a reader sees
TOP_KEYS = ("name", "services")  # no top-level volumes: /data is ./data
# The service's keys. Any other key is refused: env_file:, extends: or a merge key (<<:) would let
# docker pass variables, or another service's settings, that the environment block does not list.
# No cpus: key: docker refuses to start a container that asks for more CPUs than the host has.
SERVICE_KEYS = ("build", "extra_hosts", "environment", "volumes", "read_only", "tmpfs", "cap_drop",
                "security_opt", "healthcheck", "mem_limit", "restart")
# Files docker compose would read instead of docker-compose.yml (compose.yaml first) or merge into it.
OTHER_COMPOSE_FILES = ("compose.yaml", "compose.yml", "docker-compose.yaml", "compose.override.yaml",
                       "compose.override.yml", "docker-compose.override.yaml", "docker-compose.override.yml")
FAKE_NODES = {"drill": os.path.join(REPO, "tools", "drill", "fake_node.py"),
              "loop": os.path.join(LOOP_DIR, "fake_node.py")}
HOST_NAME = "host.docker.internal"  # the default node's host: extra_hosts maps it to the host's gateway
DATA_DIR = os.path.join(REPO, "data")  # ./data, bind-mounted at /data


def read(path):
    with open(path) as f:
        return f.read()


def environment_block(text):
    """The service's environment block as an ordered {name: value}, None for a bare name. The block is
    the lines after the one '    environment:' line, up to the first line indented less than six
    spaces; each line in it is blank, a comment, or exactly six spaces then NAME: or NAME: value."""
    lines = text.splitlines()
    starts = [i for i, line in enumerate(lines) if line == "    environment:"]
    if len(starts) != 1:
        raise AssertionError(f"docker-compose.yml has {len(starts)} '    environment:' lines, not 1")
    env = {}
    for line in lines[starts[0] + 1:]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent < 6:
            break
        m = re.fullmatch(r" {6}([A-Z][A-Z0-9_]*):(?:[ \t]+(.*?))?[ \t]*", line)
        if not m:
            raise AssertionError(f"an environment line this reader does not know: {line!r}")
        name, value = m.groups()
        if name in env:
            raise AssertionError(f"{name} is in the environment block twice")
        if value is not None and value.startswith("#"):
            value = None
        env[name] = value
    return env


def compose_keys(text):
    """(the top-level keys, {service: its keys}), each in file order. Blank lines and comments are
    skipped. A line at column 0 is a top-level key; under services:, a line of two spaces is a service
    and a line of four spaces is a key of that service; deeper lines are their values and are skipped.
    Each such line must be a plain lower-case 'key:' or 'key: value' (a value only for name:, none for
    a service, services: or volumes:), the key one this reader knows (TOP_KEYS, SERVICE_KEYS), once.
    Anything else is refused: env_file:, extends:, a merge key, a quoted or flow key, a tab, an odd
    indent under services:, a second document."""
    top, services, section, service = [], {}, None, None
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        m = re.fullmatch(r"([a-z_][a-z0-9_]*):(?:[ \t]+(.*?))?[ \t]*", line[indent:])
        key, value = m.groups() if m else (None, None)
        if value is not None and value.startswith("#"):
            value = None
        if indent == 0:
            if key not in TOP_KEYS or key in top or (value is None) == (key == "name"):
                raise AssertionError(f"a top-level line this reader does not know: {line!r}")
            top.append(key)
            section, service = key, None
        elif section != "services" or indent >= 6:
            continue
        elif indent == 2:
            if key is None or value is not None or key in services:
                raise AssertionError(f"a service line this reader does not know: {line!r}")
            service = key
            services[service] = []
        elif indent == 4 and service is not None:
            if key not in SERVICE_KEYS or key in services[service]:
                raise AssertionError(f"a key of service {service} this reader does not know: {line!r}")
            services[service].append(key)
        else:
            raise AssertionError(f"a line under services: at an indent this reader does not know: {line!r}")
    return top, services


def dockerfile_env(text):
    """The ENV settings of the Dockerfile's last stage (the runtime image), from ENV KEY=VALUE lines."""
    env = {}
    for line in text.splitlines():
        if line.startswith("FROM "):
            env = {}
        elif line.startswith("ENV "):
            if line.rstrip().endswith("\\"):
                raise AssertionError(f"an ENV line continued on the next line: {line!r}")
            for word in shlex.split(line[4:]):
                key, sep, value = word.partition("=")
                if not sep:
                    raise AssertionError(f"an ENV line not in KEY=VALUE form: {line!r}")
                env[key] = value
    return env


def service_list(text, key):
    """The list lines under one key of the service ('    key:'), up to the next line indented four
    spaces or less; blank lines and comments are skipped."""
    lines = text.splitlines()
    starts = [i for i, line in enumerate(lines) if line == f"    {key}:"]
    if len(starts) != 1:
        raise AssertionError(f"docker-compose.yml has {len(starts)} '    {key}:' lines, not 1")
    out = []
    for line in lines[starts[0] + 1:]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if len(line) - len(line.lstrip(" ")) <= 4:
            break
        out.append(line)
    return out


def runtime_stage(text):
    """The Dockerfile's last stage, from its FROM line on."""
    return text.split("\nFROM ")[-1]


def user_run(text):
    """The runtime stage's one RUN instruction that makes the user, its continued lines joined."""
    runs, cur = [], None
    for line in runtime_stage(text).splitlines():
        if cur is None and line.startswith("RUN "):
            cur = ""
        if cur is not None:
            cur += line.rstrip("\\").rstrip() + " "
            if not line.rstrip().endswith("\\"):
                runs.append(cur)
                cur = None
    made = [r for r in runs if "useradd" in r]
    if len(made) != 1:
        raise AssertionError(f"{len(made)} RUN instructions with useradd in the runtime stage, not 1")
    return made[0]


def load_fake_node(which):
    spec = importlib.util.spec_from_file_location(f"fake_node_{which}", FAKE_NODES[which])
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def loopback_up():
    """Bring up the loopback interface of this network namespace (it starts down in a new one)."""
    get_flags, set_flags, up = 0x8913, 0x8914, 0x1
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        flags = struct.unpack("16sh22x", fcntl.ioctl(s, get_flags, struct.pack("16sh22x", b"lo", 0)))[1]
        if not flags & up:
            fcntl.ioctl(s, set_flags, struct.pack("16sh22x", b"lo", flags | up))
    finally:
        s.close()


class ComposeEnvironment(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env = environment_block(read(COMPOSE))
        cls.top, cls.services = compose_keys(read(COMPOSE))
        cls.image_env = dockerfile_env(read(DOCKERFILE))

    def test_the_file_and_the_service_have_only_the_keys_this_test_knows(self):
        # env_file:, extends: or any other service key could pass variables the environment block does not list.
        self.assertEqual(self.top, list(TOP_KEYS))
        self.assertEqual(list(self.services), [SERVICE])
        self.assertEqual(sorted(self.services[SERVICE]), sorted(SERVICE_KEYS))

    def test_no_other_compose_file_is_read_instead_or_merged_in(self):
        for name in OTHER_COMPOSE_FILES:
            with self.subTest(name=name):
                self.assertFalse(os.path.lexists(os.path.join(REPO, name)), f"{name} is next to docker-compose.yml")

    def test_the_key_reader_refuses_what_it_does_not_know(self):
        good = "name: p\nservices:  # c\n  s:\n    build:\n      args:\n        A:\n    # c\n\n    restart: no  # x\n"
        self.assertEqual(compose_keys(good), (["name", "services"], {"s": ["build", "restart"]}))
        head = "name: p\nservices:\n  s:\n    build: .\n"
        for bad in ("    env_file: extra.env\n", "    extends:\n      file: base.yml\n      service: base\n",
                    "    <<: *base\n", '    "env_file": x\n', "    build: .\n", "   restart: no\n", "\tenv_file: x\n",
                    "  t: {env_file: x}\n", "x-base: &base\n  env_file: x\n", "include:\n  - other.yml\n", "---\n",
                    "services:\n", "    network_mode: host\n", "volumes:\n  data:\n"):
            with self.subTest(bad=bad), self.assertRaises(AssertionError):
                compose_keys(head + bad)
        for bad in ("services: {s: {env_file: x}}\n", "name:\n", "services:\n    build: .\n"):
            with self.subTest(bad=bad), self.assertRaises(AssertionError):
                compose_keys(bad)

    def test_every_setting_and_choice_is_passed_in_config_order_and_nothing_else(self):
        self.assertEqual(len(config.CHOICES), 6)
        self.assertEqual(list(self.env), list(config.DEFAULTS) + list(config.CHOICES))
        self.assertEqual([name for name in config.REMOVED_SELL if name in self.env], [])  # h2: neither is passed

    def test_the_node_line_is_config_py_default(self):
        # The one node URL, written out exactly as config.py holds it: the reader sees host and port.
        self.assertEqual(self.env[NODE], "${%s:-%s}" % (NODE, config.DEFAULT_NODE_URL))
        self.assertEqual(urllib.parse.urlsplit(config.DEFAULT_NODE_URL).hostname, HOST_NAME)
        self.assertEqual(list(self.env)[0], NODE)

    def test_every_setting_but_the_image_paths_and_the_node_is_a_bare_name(self):
        for name, value in self.env.items():
            if name not in IMAGE_PATHS and name != NODE:
                with self.subTest(name=name):
                    self.assertIsNone(value, f"{name} has a value in docker-compose.yml; config.py holds the defaults")

    def test_the_image_paths_fall_back_to_the_dockerfile_values_when_unset_or_empty(self):
        for name in IMAGE_PATHS:
            with self.subTest(name=name):
                image_value = self.image_env.get(name)
                self.assertTrue(image_value and image_value.startswith("/"), f"the Dockerfile ENV {name}={image_value!r}")
                # ${NAME:-x}, with the colon: x when NAME is unset and also when it is set but empty.
                self.assertEqual(self.env[name], "${%s:-%s}" % (name, image_value))

    def test_the_image_binary_path_is_where_the_dockerfile_copies_the_binary(self):
        text = read(DOCKERFILE)
        workdir = re.findall(r"^WORKDIR (\S+)$", text.split("\nFROM ")[-1], re.M)
        copies = re.findall(r"^COPY --from=build \S+ (\S+)$", text, re.M)
        self.assertEqual(len(workdir), 1)
        self.assertEqual(len(copies), 1)
        self.assertEqual(os.path.join(workdir[0], copies[0]), self.image_env["BIN"])

    @unittest.skipUnless(importlib.util.find_spec("yaml"), "PyYAML is not installed")
    def test_pyyaml_reads_the_same_environment_block(self):
        import yaml
        whole = yaml.safe_load(read(COMPOSE))
        self.assertEqual(list(whole["services"]), [SERVICE])
        self.assertEqual(whole["services"][SERVICE]["environment"], self.env)
        self.assertEqual(list(whole), self.top)
        self.assertEqual({name: list(keys) for name, keys in whole["services"].items()}, self.services)

    def test_the_reader_refuses_what_it_does_not_know(self):
        good = "    environment:\n      A:\n      # note\n\n      B: ${B:-/x}\n    volumes:\n      - d:/d\n"
        self.assertEqual(environment_block(good), {"A": None, "B": "${B:-/x}"})
        for bad in ("    environment:\n      - A=1\n", "    environment:\n      A:\n      A:\n",
                    "    environment:\n        A:\n", "x: 1\n"):
            with self.subTest(bad=bad), self.assertRaises(AssertionError):
                environment_block(bad)


class ComposeNetworkAndData(unittest.TestCase):
    """Owner packaging rules c and d: no host networking; ./data as a bind mount, no named volume."""

    def test_no_network_mode_anywhere_in_the_file(self):
        self.assertNotIn("network_mode", read(COMPOSE))

    def test_extra_hosts_maps_the_default_nodes_host_to_the_host_gateway(self):
        self.assertEqual(service_list(read(COMPOSE), "extra_hosts"), [f"      - {HOST_NAME}:host-gateway"])

    def test_data_is_the_bind_mount_of_dot_data(self):
        self.assertEqual(service_list(read(COMPOSE), "volumes"), ["      - ./data:/data"])
        self.assertEqual(dockerfile_env(read(DOCKERFILE))["OUT_DIR"], "/data")

    def test_the_repository_holds_data_gitkeep_and_ignores_the_rest_of_data(self):
        keep = os.path.join(DATA_DIR, ".gitkeep")
        self.assertTrue(os.path.isfile(keep))
        self.assertEqual(os.path.getsize(keep), 0)
        ignore = read(os.path.join(REPO, ".gitignore")).splitlines()
        self.assertLess(ignore.index("/data/*"), ignore.index("!/data/.gitkeep"))

    @unittest.skipUnless(shutil.which("git") and os.path.isdir(os.path.join(REPO, ".git")), "no git checkout here")
    def test_git_ignores_a_written_file_in_data_but_not_the_gitkeep(self):
        def ignored(rel):
            return subprocess.run(["git", "-c", "safe.directory=*", "-C", REPO, "check-ignore", "-q", "--no-index", rel],
                                  capture_output=True, timeout=30).returncode == 0
        self.assertTrue(ignored("data/dtaostats.json"))
        self.assertTrue(ignored("data/blocks/dtaostats-1.json"))
        self.assertFalse(ignored("data/.gitkeep"))


class DockerfileUser(unittest.TestCase):
    """Owner packaging rule e: the container runs as uid 1000, gid 1000, never root."""

    def test_the_runtime_image_runs_as_uid_1000_gid_1000(self):
        self.assertEqual(re.findall(r"^USER (\S+)$", runtime_stage(read(DOCKERFILE)), re.M), ["1000:1000"])

    def test_the_user_is_made_at_uid_1000_gid_1000_and_owns_data(self):
        run = user_run(read(DOCKERFILE))
        for part in ("groupadd --gid 1000 dtaostats", "useradd --uid 1000 --gid 1000 ", "install -d -o 1000 -g 1000 /data"):
            self.assertIn(part, run)
        self.assertNotIn("--system", run)

    def test_a_user_or_group_1000_of_the_base_image_is_renamed_not_added_twice(self):
        run = user_run(read(DOCKERFILE))
        for part in ("getent group 1000", "groupmod -n dtaostats", "getent passwd 1000", "usermod -l dtaostats -g 1000"):
            self.assertIn(part, run)
        self.assertTrue(run.startswith("RUN set -eu;"), run[:40])

    def test_the_status_command_runs_the_health_check(self):
        stage = runtime_stage(read(DOCKERFILE))
        self.assertIn("exec python3 /app/tools/loop/health.py", stage)
        self.assertIn("chmod 0755 /usr/local/bin/status", stage)
        self.assertLess(stage.index("/usr/local/bin/status"), stage.index("\nUSER "))  # made as root, run as 1000

    @unittest.skipUnless(os.environ.get("DTAOSTATS_IMAGE"), "DTAOSTATS_IMAGE names no built image")
    def test_the_built_image_runs_as_1000_1000(self):
        for flag in ("-u", "-g"):
            p = subprocess.run(["docker", "run", "--rm", "--network", "none", "--entrypoint", "id",
                                os.environ["DTAOSTATS_IMAGE"], flag], capture_output=True, text=True, timeout=300)
            self.assertEqual((p.returncode, p.stdout.strip()), (0, "1000"), (flag, p.stderr[-300:]))


class FakeNodeBind(unittest.TestCase):
    def test_the_bind_address_is_loopback(self):
        for which in FAKE_NODES:
            with self.subTest(node=which):
                self.assertEqual(load_fake_node(which).BIND, "127.0.0.1")

    def test_serve_refuses_any_other_address(self):
        for which in FAKE_NODES:
            node = load_fake_node(which)
            for bind in ("0.0.0.0", "", "::", "127.0.0.2", "localhost"):
                with self.subTest(node=which, bind=bind), self.assertRaises(ValueError):
                    node.serve(None, 0, bind=bind)

    def test_the_command_line_refuses_any_other_address(self):
        missing = os.path.join(TESTS, "no-such-seed.json")  # never read: the address is checked first
        for which in FAKE_NODES:
            node = load_fake_node(which)
            for bind in ("0.0.0.0", "::"):
                with self.subTest(node=which, bind=bind):
                    err = io.StringIO()
                    with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()) as out:
                        rc = node.main(["--seed", missing, "--port", "0", "--bind", bind])
                    self.assertEqual(rc, 2)
                    self.assertTrue(err.getvalue().startswith("REFUSED: the fake node listens on 127.0.0.1 only"),
                                    err.getvalue())
                    self.assertEqual(out.getvalue(), "")

    def test_a_server_from_serve_listens_on_loopback(self):
        try:
            loopback_up()
        except OSError as e:
            self.skipTest(f"the loopback interface cannot be brought up here: {e}")
        for which in FAKE_NODES:
            with self.subTest(node=which):
                server = load_fake_node(which).serve(None, 0)
                try:
                    self.assertEqual(server.server_address[0], "127.0.0.1")
                finally:
                    server.server_close()

    def test_the_drill_node_changes_its_spec_the_way_the_chain_does(self):
        node = load_fake_node("drill")
        said = {"spec": 601}
        spec = node.SpecByBlock(lambda: said["spec"])
        spec.note(100)
        self.assertEqual([(spec.at(n), spec.marker(n)) for n in (1, 100, 101)], [(601, 601)] * 3)
        said["spec"] = 602
        spec.note(100)
        spec.note(103)  # the same number again changes nothing
        self.assertEqual([(spec.at(n), spec.marker(n)) for n in (100, 101, 102, 103)],
                         [(601, 601), (602, 601), (602, 602), (602, 602)])  # 101: the block of the change
        said["spec"] = 601  # the way back, which only a drill takes: code and marker at once
        spec.note(105)
        self.assertEqual([(spec.at(n), spec.marker(n)) for n in (105, 106, 107)], [(602, 602), (601, 601), (601, 601)])
        said["spec"] = None  # no file: each block has its seed's own
        spec.note(110)
        self.assertEqual([(spec.at(n), spec.marker(n)) for n in (110, 111)], [(601, 601), (None, None)])

    def test_the_drill_node_reads_the_default_route(self):
        node = load_fake_node("drill")
        head = "Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT\n"
        rows = {True: "eth0\t00000000\t010011AC\t0003\t0\t0\t0\t00000000\t0\t0\t0\n",
                False: "eth0\t000011AC\t00000000\t0001\t0\t0\t0\t0000FFFF\t0\t0\t0\n"}
        with tempfile.TemporaryDirectory() as d:
            for want, row in rows.items():
                path = os.path.join(d, f"route-{want}")
                with open(path, "w") as f:
                    f.write(head + row)
                with self.subTest(default_route=want):
                    self.assertIs(node.default_route(path), want)
            self.assertIsNone(node.default_route(os.path.join(d, "no-such-table")))

    def test_the_drill_node_refuses_container_where_the_network_has_a_way_out(self):
        node = load_fake_node("drill")
        missing = os.path.join(TESTS, "no-such-seed.json")  # never read: the route is checked first
        for route in (True, None):
            with self.subTest(route=route), unittest.mock.patch.object(node, "default_route", return_value=route):
                err = io.StringIO()
                with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()) as out:
                    rc = node.main(["--seed", missing, "--port", "0", "--container"])
                self.assertEqual(rc, 2)
                self.assertTrue(err.getvalue().startswith("REFUSED: --container listens on 0.0.0.0 only where "),
                                err.getvalue())
                self.assertEqual(out.getvalue(), "")
                with self.assertRaises(ValueError):
                    node.serve(None, 0, bind="0.0.0.0", container=True)
        with unittest.mock.patch.object(node, "default_route", return_value=False):
            for bind in ("127.0.0.1", "", "::"):
                with self.subTest(bind=bind), self.assertRaises(ValueError):
                    node.serve(None, 0, bind=bind, container=True)

    def test_the_drill_node_listens_on_any_address_only_with_no_way_out(self):
        node = load_fake_node("drill")
        if node.default_route() is not False:
            self.skipTest("this network has a default route (tests/run.sh runs this file under unshare -rn)")
        server = node.serve(None, 0, bind="0.0.0.0", container=True)
        try:
            self.assertEqual(server.server_address[0], "0.0.0.0")
        finally:
            server.server_close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
