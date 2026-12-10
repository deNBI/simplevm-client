import glob
import os
import shutil
import tempfile
import zipfile
from distutils.version import LooseVersion
from pathlib import Path

import requests
import yaml

from simple_vm_client.ttypes import ResearchEnvironmentTemplate
from simple_vm_client.util.logger import setup_custom_logger

# from resenv.backend.Backend import Backend

TEMPLATE_NAME = "template_name"
CONDA = "conda"
ALL_TEMPLATES = [CONDA]
logger = setup_custom_logger(__name__)
FORC_VERSIONS = "forc_versions"
FORC_API_KEY = os.environ.get("FORC_API_KEY", None)
PORT = "port"
SECURITYGROUP_NAME = "securitygroup_name"
SECURITYGROUP_DESCRIPTION = "securitygroup_description"
SECURITYGROUP_SSH = "securitygroup_ssh"
DIRECTION = "direction"
PROTOCOL = "protocol"
INFORMATION_FOR_DISPLAY = "information_for_display"
NO_TEMPLATE_NAMES = [
    "packer",
    "optional",
    ".github",
    "cluster",
    "conda",
    "generic",
    "base",
]
NEEDS_FORC_SUPPORT = "needs_forc_support"
MIN_RAM = "min_ram"
MIN_CORES = "min_cores"
FILENAME = "resenv_repo"


class CommunityResenvMetadata:
    """Community-resenvs Template: Playbook-Repo + metadata.yaml (nested Format)."""

    def __init__(
        self,
        template_name: str,
        port: str,
        repo_url: str,
        repo_sha: str = "",
        title: str = "",
        description: str = "",
        logo_url: str = "",
        info_url: str = "",
        disclaimer: str = "",
        version: str = "",
    ):
        self.template_name = template_name
        self.port = port
        self.repo_url = repo_url
        self.repo_sha = repo_sha
        self.title = title
        self.description = description
        self.logo_url = logo_url
        self.info_url = info_url
        self.disclaimer = disclaimer
        self.version = version


class ResearchEnvironmentMetadata:
    def __init__(
        self,
        template_name: str,
        port: str,
        securitygroup_name: str,
        securitygroup_description: str,
        securitygroup_ssh: bool,
        direction: str,
        protocol: str,
        description: str,
        logo_url: str,
        info_url: str,
        information_for_display: str,
        title: str,
        community_driven: bool = False,
        wiki_link: str = "",
        needs_forc_support: bool = True,
        create_only_backend: bool = False,
        allow_disable_auth: bool = False,
        min_ram: int = 0,
        min_cores: int = 0,
        is_maintained: bool = True,
        forc_versions: list[str] = [],
        incompatible_versions: list[str] = [],
        disabled: bool = False,
    ):
        self.template_name = template_name
        self.port = port
        self.wiki_link = wiki_link
        self.description = description
        self.title = title
        self.community_driven = community_driven
        self.logo_url = logo_url
        self.info_url = info_url
        self.securitygroup_name = securitygroup_name
        self.securitygroup_description = securitygroup_description
        self.securitygroup_ssh = securitygroup_ssh
        self.direction = direction
        self.protocol = protocol
        self.information_for_display = information_for_display
        self.needs_forc_support = needs_forc_support
        self.min_ram = min_ram
        self.min_cores = min_cores
        self.is_maintained = is_maintained
        self.forc_versions = forc_versions
        self.incompatible_versions = incompatible_versions
        self.create_only_backend = create_only_backend
        self.allow_disable_auth = allow_disable_auth
        self.disabled = disabled


class Template(object):
    is_locked = False

    def __init__(
        self,
        github_playbook_repo: str,
        forc_backend_url: str,
        forc_api_key: str,
        community_resenvs_repos: list[str] | None = None,
    ):
        self.GITHUB_PLAYBOOKS_REPO = github_playbook_repo
        self.FORC_BACKEND_URL = forc_backend_url
        self.FORC_API_KEY = forc_api_key
        self.COMMUNITY_RESENV_REPOS = community_resenvs_repos or []
        if not self.FORC_BACKEND_URL:
            logger.info("No FORC URL defined. Skipping Forc...")
        self.TEMPLATES_URL = (
            f"{self.FORC_BACKEND_URL}templates" if self.FORC_BACKEND_URL else ""
        )
        self.BACKENDS_URL = (
            f"{self.FORC_BACKEND_URL}backends" if self.FORC_BACKEND_URL else ""
        )
        self.BACKENDS_BY_OWNER_URL = f"{self.BACKENDS_URL}/byOwner"
        self.BACKENDS_BY_TEMPLATE_URL = f"{self.BACKENDS_URL}/byTemplate"
        self._forc_allowed: dict[str, list[str]] = {}
        self._all_templates = [CONDA]
        self._loaded_resenv_metadata: dict[str, ResearchEnvironmentMetadata] = {}
        self._allowed_forc_templates: list[ResearchEnvironmentTemplate] = []
        self._community_resenvs: dict[str, CommunityResenvMetadata] = {}

        self.update_playbooks()
        self.update_community_playbooks()

    @property
    def loaded_research_env_metadata(self) -> dict[str, ResearchEnvironmentMetadata]:
        return self._loaded_resenv_metadata

    def _download_and_extract_playbooks(self) -> None:
        logger.info(f"STARTED update of playbooks from - {self.GITHUB_PLAYBOOKS_REPO}")

        # Create a temporary file for downloading and extracting the playbook
        temp_filename = tempfile.mkstemp()[1]

        try:
            r = requests.get(self.GITHUB_PLAYBOOKS_REPO)
            with open(temp_filename, "wb") as output_file:
                output_file.write(r.content)

            logger.info("Downloading Completed")

            # Extract the zip file to a temporary directory
            temp_dir = tempfile.mkdtemp()
            try:
                with zipfile.ZipFile(temp_filename, "r") as zip_ref:
                    zip_ref.extractall(temp_dir)

                # Atomically replace the old playbook directory with the new one
                shutil.rmtree(Template.get_playbook_resenvs_dir())
                for src_path in Path(temp_dir).rglob("*"):
                    rel_path = os.path.relpath(src_path, temp_dir)
                    dest_path = Path(Template.get_playbook_resenvs_dir(), rel_path)

                    if not dest_path.parent.exists():
                        dest_path.parent.mkdir(parents=True)

                    shutil.move(str(src_path), str(dest_path))

            except Exception as e:
                logger.error(f"Error downloading or extracting playbook: {e}")
                raise

        finally:
            # Clean up the temporary file and directory
            if os.path.exists(temp_filename):
                os.remove(temp_filename)

        if not os.path.exists(Template.get_playbook_resenvs_dir()):
            raise FileNotFoundError("Playbook directory does not exist")

    def _copy_resenvs_templates(self) -> None:
        resenvs_unziped_dir = next(
            filter(
                lambda f: os.path.isdir(f) and "resenvs" in f,
                glob.glob(Template.get_playbook_resenvs_dir() + "*"),
            )
        )
        shutil.copytree(
            resenvs_unziped_dir, Template.get_playbook_resenvs_dir(), dirs_exist_ok=True
        )
        shutil.rmtree(resenvs_unziped_dir, ignore_errors=True)

    def _update_loaded_templates(self) -> None:
        self._all_templates = [
            name
            for name in os.listdir(Template.get_playbook_resenvs_dir())
            if name not in NO_TEMPLATE_NAMES
            and os.path.isdir(os.path.join(Template.get_playbook_resenvs_dir(), name))
        ]

    def _load_and_update_resenv_metadata(self) -> None:
        templates_metadata = self._load_resenv_metadata()

        for template_metadata in templates_metadata:
            try:
                self._process_template_metadata(template_metadata)
            except Exception as e:
                logger.exception(
                    f"Failed to parse Metadata yml: {template_metadata}\n{e}"
                )

    def _process_template_metadata(
        self, template_metadata: ResearchEnvironmentMetadata
    ) -> None:
        if template_metadata.needs_forc_support:
            self._update_forc_allowed(template_metadata)

            if template_metadata.template_name not in self._loaded_resenv_metadata:
                self._loaded_resenv_metadata[template_metadata.template_name] = (
                    template_metadata
                )
            elif (
                self._loaded_resenv_metadata[template_metadata.template_name]
                != template_metadata
            ):
                self._loaded_resenv_metadata[template_metadata.template_name] = (
                    template_metadata
                )

    def update_playbooks(self) -> None:
        if not self.GITHUB_PLAYBOOKS_REPO:
            logger.warning(
                "Github playbooks repo URL is None. Aborting download of playbooks."
            )
            return
        Template.is_locked = True
        try:
            self._download_and_extract_playbooks()

            self._copy_resenvs_templates()

            self._update_loaded_templates()

            logger.info(f"Loaded Template Names: {self._all_templates}")
            self._load_and_update_resenv_metadata()

            self._install_ansible_galaxy_requirements()

            logger.info(f"Allowed Forc {self._forc_allowed}")
        except Exception:
            logger.exception("Could not update playbooks")
        finally:

            Template.is_locked = False

    def is_update_locked(self):
        return Template.is_locked

    def _download_and_extract_community_playbooks(self) -> None:
        for repo_url in self.COMMUNITY_RESENV_REPOS:
            logger.info(f"STARTED update of community resenvs from - {repo_url}")
            temp_filename = tempfile.mkstemp()[1]
            try:
                r = requests.get(repo_url)
                r.raise_for_status()
                with open(temp_filename, "wb") as output_file:
                    output_file.write(r.content)
                logger.info("Community resenvs download completed")
                temp_dir = tempfile.mkdtemp()
                try:
                    with zipfile.ZipFile(temp_filename, "r") as zip_ref:
                        zip_ref.extractall(temp_dir)
                    entries = list(Path(temp_dir).iterdir())
                    if len(entries) == 1 and entries[0].is_dir():
                        temp_dir = str(entries[0])
                    dest_dir = Template.get_playbook_community_resenvs_dir()
                    # Clean the entire dest dir before moving files in
                    if os.path.isdir(dest_dir):
                        shutil.rmtree(dest_dir)
                    os.makedirs(dest_dir, exist_ok=True)
                    for src_path in Path(temp_dir).rglob("*"):
                        rel_path = os.path.relpath(src_path, temp_dir)
                        dest_path = Path(dest_dir, rel_path)
                        dest_path.parent.mkdir(parents=True, exist_ok=True)
                        shutil.move(str(src_path), str(dest_path))
                finally:
                    shutil.rmtree(temp_dir, ignore_errors=True)
            finally:
                if os.path.exists(temp_filename):
                    os.remove(temp_filename)

    def _load_community_resenv_metadata(self) -> None:
        community_dir = Template.get_playbook_community_resenvs_dir()
        if not os.path.isdir(community_dir):
            return
        for entry in os.listdir(community_dir):
            entry_path = os.path.join(community_dir, entry)
            if not os.path.isdir(entry_path):
                continue
            for meta_file in ("metadata.yaml", "metadata.yml", "metadata.json"):
                meta_path = os.path.join(entry_path, meta_file)
                if os.path.isfile(meta_path):
                    self._process_community_metadata(meta_path, entry)
                    break

    def _process_community_metadata(self, meta_path: str, template_name: str) -> None:
        with open(meta_path) as f:
            data = yaml.load(f, Loader=yaml.FullLoader) or {}
        info = data.get("info", {}) or {}
        source = data.get("source", {}) or {}
        display = data.get("information_for_display", {}) or {}
        try:
            metadata = CommunityResenvMetadata(
                template_name=info.get("template_name", template_name),
                port=str(info.get("port", "")),
                repo_url=source.get("repo_url", ""),
                repo_sha=source.get("repo_sha", ""),
                title=display.get("title", "") or "",
                description=display.get("description", "") or "",
                logo_url=display.get("logo_url", "") or "",
                info_url=display.get("info_url", "") or "",
                disclaimer=display.get("disclaimer", "") or "",
                version=display.get("version", "") or "",
            )
        except Exception as e:
            logger.exception(f"Failed to parse community metadata {meta_path}: {e}")
            return
        self._community_resenvs[metadata.template_name] = metadata
        logger.info(
            f"Loaded community resenv: {metadata.template_name} "
            f"(repo={metadata.repo_url}, sha={metadata.repo_sha})"
        )

    def update_community_playbooks(self) -> None:
        if not self.COMMUNITY_RESENV_REPOS:
            return
        Template.is_locked = True
        try:
            self._download_and_extract_community_playbooks()
            self._load_community_resenv_metadata()
            logger.info(
                f"Loaded community resenvs: {list(self._community_resenvs.keys())}"
            )
        except Exception:
            logger.exception("Could not update community playbooks")
        finally:
            Template.is_locked = False

    def get_community_resenv_metadata(
        self, template_name: str
    ) -> CommunityResenvMetadata | None:
        return self._community_resenvs.get(template_name)

    def _get_forc_templates(self) -> list[dict]:
        if self.TEMPLATES_URL:
            try:
                response = requests.get(
                    self.TEMPLATES_URL,
                    timeout=(30, 30),
                    headers={"X-API-KEY": self.FORC_API_KEY},
                )
                response.raise_for_status()  # Raise HTTPError for bad responses
                return response.json()
            except requests.RequestException as e:
                logger.exception(f"Error while fetching FORC templates: {e}")
        return []

    def cross_check_forc_image(self, tags: list[str]) -> bool:
        try:
            templates = self._get_forc_templates()
        except Exception:
            logger.exception("Could not get templates from FORC.")
            templates = []

        cross_tags = set(self._all_templates).intersection(tags)

        for template_dict in templates:
            template_name = template_dict["name"]

            if template_name in self._forc_allowed and template_name in cross_tags:
                template_version = template_dict["version"]
                if template_version in self._forc_allowed[template_name]:
                    return True

        return False

    @staticmethod
    def get_playbook_dir() -> str:
        Path(f"{os.path.dirname(os.path.realpath(__file__))}/plays/").mkdir(
            parents=True, exist_ok=True
        )
        dir_path = f"{os.path.dirname(os.path.realpath(__file__))}/plays/"
        return dir_path

    @staticmethod
    def get_playbook_community_resenvs_dir() -> str:
        dir = f"{os.path.dirname(os.path.realpath(__file__))}/plays/community_resenvs/"
        Path(dir).mkdir(parents=True, exist_ok=True)
        return dir

    @staticmethod
    def get_playbook_resenvs_dir() -> str:
        Path(f"{os.path.dirname(os.path.realpath(__file__))}/plays/resenvs/").mkdir(
            parents=True, exist_ok=True
        )
        dir_path = f"{os.path.dirname(os.path.realpath(__file__))}/plays/resenvs/"
        return dir_path

    def _add_forc_allowed_template(self, metadata: ResearchEnvironmentMetadata) -> None:
        if metadata.needs_forc_support:
            logger.info(f"Add {metadata.template_name} - to allowed templates")
            template = ResearchEnvironmentTemplate(
                template_name=metadata.template_name,
                title=metadata.title,
                description=metadata.description,
                logo_url=metadata.logo_url,
                info_url=metadata.info_url,
                port=int(metadata.port),
                incompatible_versions=metadata.incompatible_versions,
                securitygroup_name=metadata.securitygroup_name,
                is_maintained=metadata.is_maintained,
                information_for_display=metadata.information_for_display,
                min_ram=metadata.min_ram,
                min_cores=metadata.min_cores,
                create_only_backend=metadata.create_only_backend,
                allow_disable_auth=metadata.allow_disable_auth,
            )
            self._allowed_forc_templates.append(template)

    def _add_community_template(self, metadata: CommunityResenvMetadata) -> None:
        logger.info(f"Add community template {metadata.template_name} to allowed")
        information_for_display: dict[str, str] = {}
        if metadata.disclaimer:
            information_for_display["disclaimer"] = metadata.disclaimer
        if metadata.version:
            information_for_display["version"] = metadata.version
        template = ResearchEnvironmentTemplate(
            template_name=metadata.template_name,
            title=metadata.title,
            description=metadata.description,
            logo_url=metadata.logo_url,
            info_url=metadata.info_url,
            port=int(metadata.port) if metadata.port else 0,
            incompatible_versions=[],
            securitygroup_name=f"_{metadata.template_name}",
            is_maintained=False,
            information_for_display=information_for_display,
            min_ram=0,
            min_cores=0,
            create_only_backend=False,
            allow_disable_auth=False,
        )
        self._allowed_forc_templates.append(template)

    def _load_resenv_metadata(self) -> list[ResearchEnvironmentMetadata]:
        templates_metadata = []

        for template in self._all_templates:
            if template not in NO_TEMPLATE_NAMES:
                template_metadata_name = f"{template}_metadata.yml"
                try:
                    metadata_path = os.path.join(
                        Template.get_playbook_resenvs_dir(),
                        template,
                        template_metadata_name,
                    )

                    loaded_metadata = self._load_yaml(metadata_path)

                    research_environment_metadata: ResearchEnvironmentMetadata = (
                        ResearchEnvironmentMetadata(**loaded_metadata)
                    )
                    if not research_environment_metadata.disabled:
                        self._add_forc_allowed_template(research_environment_metadata)
                        templates_metadata.append(research_environment_metadata)
                    else:
                        logger.info(f"{template_metadata_name} disabled. Skipping...")
                except Exception as e:
                    self._handle_metadata_exception(template_metadata_name, template, e)

        return templates_metadata

    def _load_yaml(self, file_path: str) -> dict:
        with open(file_path) as template_metadata:
            return yaml.load(template_metadata, Loader=yaml.FullLoader) or {}

    def _handle_metadata_exception(
        self, template_metadata_name: str, template: str, exception: Exception
    ) -> None:
        logger.exception(
            f"Failed to load Metadata yml: {template_metadata_name}\n{str(exception)}"
        )

    def get_template_version_for(self, template: str) -> str:
        template_versions: list[str] = self._forc_allowed.get(template)  # type: ignore
        if template_versions:
            return template_versions[0]
        return ""

    def _install_ansible_galaxy_requirements(self):
        logger.info("Installing Ansible galaxy requirements..")
        stream = os.popen(
            f"ansible-galaxy install -r {Template.get_playbook_resenvs_dir()}/packer/requirements.yml"
        )
        output = stream.read()
        logger.info(output)

    def get_allowed_templates(self) -> list[ResearchEnvironmentTemplate]:
        for metadata in self._community_resenvs.values():
            self._add_community_template(metadata)
        logger.info("Allowed templates:")
        for template in self._allowed_forc_templates:
            logger.info(template)

        return self._allowed_forc_templates

    def _get_forc_template_version(
        self, template_name: str, forc_version: str
    ) -> requests.Response:
        get_url = f"{self.TEMPLATES_URL}/{template_name}/{forc_version}"
        logger.info(f"Get Forc Template Version - {get_url}")
        return requests.get(
            get_url,
            timeout=(30, 30),
            headers={"X-API-KEY": self.FORC_API_KEY},
        )

    def _update_forc_allowed_versions(
        self, name: str, allowed_versions: list[str]
    ) -> None:
        allowed_versions.sort(key=LooseVersion, reverse=True)
        self._forc_allowed[name] = allowed_versions

    def _update_forc_allowed(
        self, template_metadata: ResearchEnvironmentMetadata
    ) -> None:
        if not template_metadata.needs_forc_support:
            return

        name = template_metadata.template_name
        allowed_versions = []

        for forc_version in template_metadata.forc_versions:
            try:
                response = self._get_forc_template_version(
                    template_name=name, forc_version=forc_version
                )
                if response.status_code == 200:
                    allowed_versions.append(forc_version)
            except requests.Timeout as e:
                logger.error(f"Checking template/version timed out. {e}")

        self._update_forc_allowed_versions(name, allowed_versions)
