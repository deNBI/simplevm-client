import os
import shlex
import shutil
import subprocess
import time
import urllib.parse
import zipfile
from tempfile import NamedTemporaryFile, TemporaryDirectory

import redis
import requests
import ruamel.yaml

from simple_vm_client.forc_connector.template.template import (
    CommunityResenvMetadata,
    Template,
)
from simple_vm_client.ttypes import CondaPackage
from simple_vm_client.util.logger import setup_custom_logger
from simple_vm_client.util.state_enums import VmTaskStates

CONDA = "conda"
MOSH = "mosh"
OPTIONAL = "optional"
logger = setup_custom_logger(__name__)


class Playbook(object):
    def __init__(
        self,
        ip: str,
        port: int,
        research_environment_template: str,
        research_environment_template_version: str,
        create_only_backend: bool,
        conda_packages: list[CondaPackage],
        apt_packages: list[str],
        osi_private_key: str,
        public_key: str,
        pool: redis.ConnectionPool,
        cloud_site: str,
        base_url: str,
        community_resenv_metadata: CommunityResenvMetadata | None = None,
    ):
        self.cloud_site: str = cloud_site
        self.community_resenv_metadata = community_resenv_metadata
        self.inventory_group: str = "vm"
        self._community_play_vars: dict = {}
        self.redis: redis.Redis = redis.Redis(connection_pool=pool)  # redis connection
        self.yaml_exec = ruamel.yaml.YAML()  # yaml writer/reader
        self.vars_files: list[str] = []  # _vars_file.yml to read
        self.tasks: list[dict[str, str]] = []  # task list
        self.always_tasks: list[dict[str, str]] = []
        self.conda_packages = conda_packages
        self.apt_packages = apt_packages
        self.process: subprocess.Popen = None  # type: ignore
        self.research_environment_template_version = (
            research_environment_template_version
        )
        self.create_only_backend = create_only_backend
        self.returncode: int = -1
        self.stdout: str = ""
        self.stderr: str = ""
        self.research_environment_template = research_environment_template
        self.base_url = base_url
        # init temporary directories and mandatory generic files

        self.directory: TemporaryDirectory = TemporaryDirectory(
            dir=f"{Template.get_playbook_dir()}"
        )
        self.private_key = NamedTemporaryFile(
            mode="w+", dir=self.directory.name, delete=False, prefix="private_key_"
        )
        self.private_key.write(osi_private_key)
        self.private_key.close()

        self.log_file_stdout = NamedTemporaryFile(
            mode="w+", dir=self.directory.name, delete=False, prefix="log_stdout_"
        )
        self.log_file_stderr = NamedTemporaryFile(
            mode="w+", dir=self.directory.name, delete=False, prefix="log_stderr_"
        )

        # create the custom playbook and save its name
        self.playbook_exec_name: str = "generic_playbook.yml"
        self.copy_playbooks_and_init(public_key)

        # create inventory
        self.inventory = NamedTemporaryFile(
            mode="w+", dir=self.directory.name, delete=False, prefix="inventory_"
        )

        inventory_string = (
            f"[{self.inventory_group}]\n{ip}:{str(port)} ansible_user=ubuntu "
            f"ansible_ssh_private_key_file={self.private_key.name} "
            f"ansible_python_interpreter=/usr/bin/python3"
        )
        self.inventory.write(inventory_string)
        self.inventory.close()

        # Timeout tracking
        self.IDLE_TIMEOUT = 60 * 60 if self.community_resenv_metadata else 20 * 60
        self._start_time = None
        self._last_log_size_stdout = 0
        self._last_log_size_stderr = 0
        self._last_idle_since = None

    def copy_and_init_change_keys(self, public_key) -> None:
        shutil.copy(
            Template.get_playbook_dir() + "/change_key.yml", self.directory.name
        )
        shutil.copy(
            Template.get_playbook_dir() + "/change_key_vars_file.yml",
            self.directory.name,
        )
        with open(
            self.directory.name + "/change_key_vars_file.yml", mode="r"
        ) as key_file:
            data_ck = self.yaml_exec.load(key_file)
            data_ck["change_key_vars"]["key"] = public_key.strip('"')
        with open(
            self.directory.name + "/change_key_vars_file.yml", mode="w"
        ) as key_file:
            self.yaml_exec.dump(data_ck, key_file)
        self.add_to_playbook_always_lists("change_key")

    def copy_playbooks_and_init(self, public_key: str) -> None:
        # go through every wanted playbook
        # start with conda packages
        self.copy_and_init_conda_packages()
        self.copy_and_init_apt_packages()
        if self.community_resenv_metadata:
            self.copy_and_init_community_resenv()
        else:
            self.copy_and_init_research_environment()
        self.copy_and_init_change_keys(public_key=public_key)
        shutil.copytree(
            f"{Template.get_playbook_resenvs_dir()}",
            self.directory.name,
            dirs_exist_ok=True,
        )

        # write all vars_files and tasks in generic_playbook
        shutil.copy(
            Template.get_playbook_dir() + "/" + self.playbook_exec_name,
            self.directory.name,
        )

        with open(
            self.directory.name + "/" + self.playbook_exec_name, mode="r"
        ) as generic_playbook:
            data_gp = self.yaml_exec.load(generic_playbook)
            data_gp[0]["vars_files"] = self.vars_files
            data_gp[0]["tasks"][0]["block"] = self.tasks
            data_gp[0]["tasks"][0]["always"] = self.always_tasks
            if self._community_play_vars:
                existing_vars = data_gp[0].get("vars") or {}
                existing_vars.update(self._community_play_vars)
                data_gp[0]["vars"] = existing_vars
            data_gp[0]["hosts"] = self.inventory_group
        with open(
            self.directory.name + "/" + self.playbook_exec_name, mode="w"
        ) as generic_playbook:
            self.yaml_exec.dump(data_gp, generic_playbook)

    def copy_and_init_research_environment(self) -> None:
        if not self.research_environment_template or self.create_only_backend:
            return

        shutil.copytree(
            f"{Template.get_playbook_resenvs_dir()}{self.research_environment_template}",
            self.directory.name,
            dirs_exist_ok=True,
        )

        site_specific_yml = (
            f"/{self.research_environment_template}{'-' + self.cloud_site}.yml"
        )
        playbook_name_local = self.research_environment_template
        if os.path.isfile(self.directory.name + site_specific_yml):
            playbook_name_local = (
                self.research_environment_template + "-" + self.cloud_site
            )
        playbook_var_yml = f"/{self.research_environment_template}_vars_file.yml"

        try:
            with open(self.directory.name + playbook_var_yml, mode="r") as variables:
                data = self.yaml_exec.load(variables)

                data[self.research_environment_template + "_vars"][
                    "template_version"
                ] = self.research_environment_template_version
                data[self.research_environment_template + "_vars"][
                    "create_only_backend"
                ] = self.create_only_backend
                data[self.research_environment_template + "_vars"][
                    "base_url"
                ] = self.base_url
            with open(self.directory.name + playbook_var_yml, mode="w") as variables:
                self.yaml_exec.dump(data, variables)
                self.add_to_playbook_lists(
                    playbook_name_local, self.research_environment_template
                )
        except (shutil.Error, IOError):
            logger.exception("Could not copy research environment template data")
            self.add_tasks_only(playbook_name_local)

    def copy_and_init_community_resenv(self) -> None:
        metadata = self.community_resenv_metadata
        logger.info(
            f"Deploying community resenv {metadata.template_name} "
            f"from {metadata.repo_url} (sha={metadata.repo_sha or 'main'})"
        )

        repo_dir = self._download_community_playbook_repo(
            metadata.repo_url, metadata.repo_sha
        )

        playbook_name = self._detect_community_playbook(repo_dir)
        host_group = self._get_community_host_group(repo_dir, playbook_name)
        self.inventory_group = host_group
        logger.info(f"Community playbook host group: {host_group}")

        # Extract tasks from the community playbook (which is a full play)
        # and write them as a task file for import_tasks
        src_playbook = os.path.join(repo_dir, playbook_name)
        with open(src_playbook) as f:
            content = f.read()
        plays = list(self.yaml_exec.load_all(content))
        community_tasks = []
        community_vars = {}
        for play in plays:
            play_dict = None
            if isinstance(play, dict):
                play_dict = play
            elif isinstance(play, (list, tuple)) and len(play) > 0:
                if isinstance(play[0], dict):
                    play_dict = play[0]
            if play_dict:
                if "vars" in play_dict and play_dict["vars"]:
                    community_vars.update(play_dict["vars"])
                if "tasks" in play_dict:
                    community_tasks.extend(play_dict["tasks"])

        task_file = os.path.join(self.directory.name, "community_playbook.yml")
        with open(task_file, "w") as f:
            self.yaml_exec.dump(community_tasks, f)

        playbook_var_yml = "/community_playbook_vars_file.yml"
        vars_path = self.directory.name + playbook_var_yml
        with open(vars_path, mode="w") as variables:
            community_vars_dict = {
                "template_version": metadata.version,
                "create_only_backend": self.create_only_backend,
            }
            data = {"community_playbook_vars": community_vars_dict}
            self.yaml_exec.dump(data, variables)

        # Add community vars + deployment vars to the generic playbook
        self._community_play_vars = community_vars
        self._community_play_vars["base_url"] = self.base_url
        if self.base_url:
            self._community_play_vars["location_url"] = self.base_url
        self.add_to_playbook_lists("community_playbook", "community_playbook")

    def _download_community_playbook_repo(self, repo_url: str, repo_sha: str) -> str:
        """Download and extract a community playbook repo. Returns the extracted dir."""
        parsed = urllib.parse.urlparse(repo_url)
        is_github = parsed.netloc == "github.com"
        if repo_sha:
            url = f"{repo_url}/archive/{repo_sha}.zip"
        else:
            url = f"{repo_url}/archive/refs/heads/main.zip"

        logger.info(f"Downloading community playbook repo: {url}")
        r = requests.get(url, timeout=60)
        r.raise_for_status()

        temp_filename = NamedTemporaryFile(
            dir=self.directory.name, delete=False, prefix="community_repo_"
        ).name
        with open(temp_filename, "wb") as f:
            f.write(r.content)

        dest_dir = os.path.join(self.directory.name, "community_repo")
        with zipfile.ZipFile(temp_filename, "r") as zip_ref:
            zip_ref.extractall(dest_dir)
        os.remove(temp_filename)

        inner = next(iter(os.listdir(dest_dir)))
        extracted_dir = os.path.join(dest_dir, inner)
        logger.info(f"Community playbook repo extracted to {extracted_dir}")
        return extracted_dir

    def _detect_community_playbook(self, repo_dir: str) -> str:
        candidates = [
            "playbook.yaml",
            "playbook.yml",
            "site.yaml",
            "site.yml",
            "main.yaml",
            "main.yml",
            "deploy.yaml",
            "deploy.yml",
        ]
        for name in candidates:
            if os.path.isfile(os.path.join(repo_dir, name)):
                return name
        # Fallback: first YAML file in root that looks like a playbook
        for name in os.listdir(repo_dir):
            if name.endswith((".yaml", ".yml")):
                path = os.path.join(repo_dir, name)
                try:
                    with open(path) as f:
                        content = f.read()
                    if "hosts:" in content and (
                        "tasks:" in content or "name:" in content
                    ):
                        return name
                except Exception:
                    continue
        raise FileNotFoundError(
            f"No community playbook found in repo dir {repo_dir}. "
            f"Expected one of: {candidates}"
        )

    def _get_community_host_group(self, repo_dir: str, playbook_name: str) -> str:
        playbook_path = os.path.join(repo_dir, playbook_name)
        with open(playbook_path) as f:
            content = f.read()
        plays = list(self.yaml_exec.load_all(content))
        for play in plays:
            # ruamel may return a CommentedSeq wrapping the play dict
            play_dict = None
            if isinstance(play, dict):
                play_dict = play
            elif isinstance(play, (list, tuple)) and len(play) > 0:
                if isinstance(play[0], dict):
                    play_dict = play[0]
            if play_dict and "hosts" in play_dict:
                host = str(play_dict["hosts"])
                if host.startswith("(") and host.endswith(")"):
                    host = host[1:-1]
                return host.split(",")[0].strip()
        raise ValueError(f"No hosts found in {playbook_name}")

    def copy_and_init_apt_packages(self) -> None:
        if not self.apt_packages:
            return

        site_specific_yml = f"{OPTIONAL}{'-' + self.cloud_site}.yml"
        playbook_name_local = OPTIONAL

        if os.path.isfile(Template.get_playbook_dir() + site_specific_yml):
            playbook_name_local = OPTIONAL + "-" + self.cloud_site

        playbook_yml = f"{playbook_name_local}.yml"
        playbook_var_yml = f"{OPTIONAL}_vars_file.yml"

        try:
            full_playbook_path = os.path.join(Template.get_playbook_dir(), playbook_yml)
            # Copy playbook YAML
            shutil.copy(full_playbook_path, self.directory.name)

            try:
                full_vars_path = os.path.join(
                    Template.get_playbook_dir(), playbook_var_yml
                )
                # Copy playbook vars YAML
                shutil.copy(full_vars_path, self.directory.name)

                # Update apt_packages in playbook vars YAML
                with open(
                    os.path.join(self.directory.name, playbook_var_yml), mode="r"
                ) as variables:
                    data = self.yaml_exec.load(variables)
                    data["apt_packages"] = self.apt_packages

                # Save updated playbook vars YAML
                with open(
                    os.path.join(self.directory.name, playbook_var_yml), mode="w"
                ) as variables:
                    self.yaml_exec.dump(data, variables)

                # Add to playbook lists
                self.add_to_playbook_lists(playbook_name_local, OPTIONAL)

            except (shutil.Error, IOError):
                logger.exception("Could not copy apt packages")
                self.add_tasks_only(playbook_name_local)

        except (shutil.Error, IOError):
            logger.exception("Could not copy apt packages")

    def copy_and_init_conda_packages(self) -> None:
        if not self.conda_packages:
            return

        shutil.copytree(
            f"{Template.get_playbook_resenvs_dir()}{CONDA}",
            self.directory.name,
            dirs_exist_ok=True,
        )

        site_specific_yml = f"/{CONDA}{'-' + self.cloud_site}.yml"
        playbook_name_local = CONDA
        if os.path.isfile(self.directory.name + site_specific_yml):
            playbook_name_local = CONDA + "-" + self.cloud_site
        playbook_var_yml = f"/{CONDA}_vars_file.yml"

        try:
            with open(self.directory.name + playbook_var_yml, mode="r") as variables:
                data = self.yaml_exec.load(variables)
                p_dict = {}

                for conda_package in self.conda_packages:
                    p_dict.update(
                        {
                            conda_package.name: {
                                "version": conda_package.version,
                                "build": conda_package.build,
                            }
                        }
                    )
                data[CONDA + "_vars"]["packages"] = p_dict
            with open(self.directory.name + playbook_var_yml, mode="w") as variables:
                self.yaml_exec.dump(data, variables)
            self.add_to_playbook_lists(playbook_name_local, CONDA)
        except (shutil.Error, IOError):
            logger.exception(
                f"Could not open - {self.directory.name + playbook_var_yml}"
            )
            self.add_tasks_only(playbook_name_local)

    def add_to_playbook_lists(
        self, playbook_name_local: str, playbook_name: str
    ) -> None:
        self.vars_files.append(playbook_name + "_vars_file.yml")
        self.tasks.append(
            dict(
                name=f"Running {playbook_name_local} tasks",
                import_tasks=playbook_name_local + ".yml",
            )
        )
        logger.info(
            "Added playbook: "
            + playbook_name_local
            + ".yml"
            + ", vars file: "
            + playbook_name
            + "_vars_file.yml"
        )

    def add_tasks_only(self, playbook_name: str) -> None:
        self.tasks.append(
            dict(
                name=f"Running {playbook_name} tasks",
                import_tasks=playbook_name + ".yml",
            )
        )

    def add_to_playbook_always_lists(self, playbook_name: str) -> None:
        self.vars_files.append(playbook_name + "_vars_file.yml")
        self.always_tasks.append(
            dict(
                name=f"Running {playbook_name} tasks",
                import_tasks=playbook_name + ".yml",
            )
        )

    def add_always_tasks_only(self, playbook_name: str) -> None:
        self.always_tasks.append(
            dict(
                name=f"Running {playbook_name} tasks",
                import_tasks=playbook_name + ".yml",
            )
        )

    def run_it(self) -> None:
        self._start_time = time.time()
        self._last_log_size_stdout = 0
        self._last_log_size_stderr = 0
        self._last_idle_since = None
        command_string = f"/usr/local/bin/ansible-playbook -v -i {self.inventory.name} {self.directory.name}/{self.playbook_exec_name}"
        command_string = shlex.split(command_string)  # type: ignore
        logger.info(f"Run Playbook for {self.playbook_exec_name} - [{command_string}]")
        self.process = subprocess.Popen(
            command_string,
            stdout=self.log_file_stdout,
            stderr=self.log_file_stderr,
            universal_newlines=True,
        )

    def check_status(self, openstack_id: str) -> int:
        logger.info(f"Check Status Playbook for VM {openstack_id}")

        # Check idle timeout before process poll
        done = self.process.poll()
        logger.info(f"Status Playbook for VM {openstack_id}: {done}")

        if done is None:
            if self._start_time is not None:
                elapsed = time.time() - self._start_time
                try:
                    current_stdout_size = os.path.getsize(self.log_file_stdout.name)
                    current_stderr_size = os.path.getsize(self.log_file_stderr.name)
                except OSError:
                    current_stdout_size = 0
                    current_stderr_size = 0

                if (
                    current_stdout_size == self._last_log_size_stdout
                    and current_stderr_size == self._last_log_size_stderr
                ):
                    if self._last_idle_since is None:
                        self._last_idle_since = time.time()
                    idle_duration = time.time() - self._last_idle_since
                    if idle_duration > self.IDLE_TIMEOUT:
                        logger.warning(
                            f"Playbook for (openstack_id) {openstack_id} is stuck "
                            f"(idle for {idle_duration:.0f}s > {self.IDLE_TIMEOUT}s). Terminating."
                        )
                        self.process.terminate()
                        self.returncode = self.process.returncode
                        self.process.wait()
                        self.redis.hset(
                            openstack_id, "status", VmTaskStates.PLAYBOOK_FAILED.value
                        )
                        return -1
                    logger.info(
                        f"Playbook for (openstack_id) {openstack_id} idle "
                        f"({idle_duration:.0f}s, total {elapsed:.0f}s)."
                    )
                else:
                    self._last_idle_since = None
                    self._last_log_size_stdout = current_stdout_size
                    self._last_log_size_stderr = current_stderr_size
                    logger.info(
                        f"Playbook for (openstack_id) {openstack_id} still in progress "
                        f"(elapsed: {elapsed:.0f}s)."
                    )
            else:
                logger.info(
                    f"Playbook for (openstack_id) {openstack_id} still in progress."
                )
            return 3
        elif done != 0:
            logger.info(f"Playbook for (openstack_id) {openstack_id} has failed.")
            self.redis.hset(openstack_id, "status", VmTaskStates.PLAYBOOK_FAILED.value)
            self.returncode = self.process.returncode
            self.process.wait()
        else:
            logger.info(f"Playbook for (openstack_id) {openstack_id} is successful.")
            self.redis.hset(
                openstack_id, "status", VmTaskStates.PLAYBOOK_SUCCESSFUL.value
            )

            self.returncode = self.process.returncode
            self.process.wait()
        return done

    def get_logs(self) -> tuple[int, str, str]:
        self.log_file_stdout.seek(0, 0)
        lines_stdout = self.log_file_stdout.readlines()
        for line in lines_stdout:
            self.stdout += line
        self.log_file_stderr.seek(0, 0)
        line_stderr = self.log_file_stderr.readlines()
        for line in line_stderr:
            self.stderr += line
        return self.returncode, self.stdout, self.stderr

    def cleanup(self, openstack_id: str) -> None:
        self.directory.cleanup()
        self.redis.delete(openstack_id)

    def stop(self, openstack_id: str) -> None:
        self.process.terminate()
        rc, stdout, stderr = self.get_logs()
        logs_to_save = {"returncode": rc, "stdout": stdout, "stderr": stderr}
        self.redis.hset(name=f"pb_logs_{openstack_id}", mapping=logs_to_save)  # type: ignore
        self.cleanup(openstack_id)
