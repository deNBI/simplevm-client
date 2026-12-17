import re
import secrets

import requests
import yaml
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from simple_vm_client.ttypes import (
    ClusterInfo,
    ClusterInstance,
    ClusterInstanceMetadata,
    ClusterLog,
    ClusterMessage,
    ClusterNotFoundException,
    ClusterState,
)
from simple_vm_client.util.logger import setup_custom_logger

logger = setup_custom_logger(__name__)
DEFAULT_TIMEOUT = (5, 30)
# Default RabbitMQ broker portion (host:port + vhost) for the Pulsar BYOC
# message-queue URL. Overridable per cluster via start_cluster's
# ``pulsar_broker`` argument.
DEFAULT_PULSAR_BROKER = "mq.galaxyproject.eu:5671//pulsar/"

# Strict shape for a Pulsar broker portion (host:port//vhost).
# host: hostname or IPv4 (no ':', '/', '@', or whitespace).
# port: 1-65535.
# vhost: optional (empty = the RabbitMQ default vhost '/'), URI-safe segments
#        [A-Za-z0-9._~-] separated by '/', with an optional trailing '/'. No
#        whitespace, no '//' inside, no leading '/', no other special chars.
_PULSAR_BROKER_RE = re.compile(
    r"^(?P<host>[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?)"
    r":(?P<port>[1-9][0-9]{0,4})"
    r"//(?P<vhost>(?:[A-Za-z0-9._~-]+/)*[A-Za-z0-9._~-]*)$"
)


def sanitize_pulsar_mq_username(cluster_name: str) -> str:
    """Derive a RabbitMQ username from the cluster name that satisfies the
    Galaxy BYOC constraints:
      * only [a-z0-9_]
      * no double underscore ('__')
      * must not end with '_' or '_boyc'
      * 3-32 characters total

    Deterministic from the cluster name (so the user can predict it). Falls back
    to a generated hex base if the name yields too little.
    """
    base = (cluster_name or "").lower()
    # Keep only allowed chars (drops '-', spaces, everything else).
    base = re.sub(r"[^a-z0-9_]", "", base)
    # Collapse runs of underscores to a single one (no '__').
    base = re.sub(r"_+", "_", base)
    # Strip a leading underscore.
    base = base.lstrip("_")
    # Strip a trailing '_boyc' (and the underscore before it), then any
    # trailing '_' left over.
    base = re.sub(r"_?boyc$", "", base)
    base = base.rstrip("_")
    if len(base) < 3:
        # Too short: use a generated hex base so we always have 3+ chars.
        base = secrets.token_hex(4)
    if len(base) > 32:
        base = base[:32]
        # Trimming can re-expose a trailing '_'; strip it (and '_boyc').
        base = re.sub(r"_?boyc$", "", base).rstrip("_")
        if len(base) < 3:
            base = secrets.token_hex(4)
    return base


def validate_pulsar_broker(broker: str) -> str:
    """Validate and normalize a Pulsar broker portion (host:port//vhost).

    Returns the broker with the vhost URL-quoted (safe for embedding in the
    amqp URL). Raises ``ValueError`` with a clear message if the shape is
    invalid.
    """
    if not broker or not isinstance(broker, str):
        raise ValueError("pulsar_broker must be a non-empty string (host:port//vhost)")
    candidate = broker.strip()
    if "  " in candidate or candidate != candidate.strip():
        # Leading/trailing/inner-double whitespace is not a valid host:port//vhost.
        pass
    if any(ch.isspace() for ch in candidate):
        raise ValueError(
            "pulsar_broker must not contain whitespace "
            "(expected format: host:port//vhost, e.g. 'mq.galaxyproject.eu:5671//pulsar/')"
        )
    match = _PULSAR_BROKER_RE.match(candidate)
    if not match:
        raise ValueError(
            "invalid pulsar_broker "
            f"({candidate!r}); expected 'host:port//vhost' with port 1-65535 and a "
            "non-empty vhost, e.g. 'mq.galaxyproject.eu:5671//pulsar/'"
        )
    port = int(match.group("port"))
    if port > 65535:
        raise ValueError(f"pulsar_broker port out of range (1-65535): {port}")
    host = match.group("host")
    vhost = match.group("vhost")
    # The vhost must not contain '//' (exactly one '//' separator) and must not
    # start with '/'. A trailing '/' (the Galaxy convention, e.g. 'pulsar/') is
    # allowed and kept as-is (it is part of the vhost path, not a query value).
    if "//" in vhost or vhost.startswith("/"):
        raise ValueError(
            "invalid pulsar_broker vhost "
            f"({vhost!r}); the vhost must not contain '//' or start with '/'"
        )
    return f"{host}:{port}//{vhost}"


class BibigridConnector:
    def __init__(self, config_file: str):
        logger.info("Initializing Bibigrid Connector")

        self._BIBIGRID_MODES: str = ""
        self._BIBIGRID_HOST: str = ""
        self._BIBIGRID_PORT: str = ""
        self._BIBIGRID_ANSIBLE_ROLES = []
        self._BIBIGRID_LOCAL_DNS_LOOKUP = False
        self._BIBIGRID_EP = ""
        self._BIBIGRID_USE_MASTER_WITH_PUBLIC_IP: bool = False
        self._GATEWAY_IP = ""
        self._PORT_FUNCTION = ""
        self._PRODUCTION = True
        self._DEFAULT_SECURITY_GROUP_NAME: str = "defaultSimpleVM"
        self.activated = False

        self.load_config_yml(config_file=config_file)
        self.session = self._create_session()

    def _create_session(self):
        session = requests.Session()
        session.headers.update({"Content-Type": "application/json"})
        session.verify = self._PRODUCTION if self._PRODUCTION is not None else True
        retry = Retry(
            total=3,
            backoff_factor=0.3,
            status_forcelist=[429, 500, 502, 503, 504],
            allowed_methods=["GET", "POST", "DELETE"],
        )

        adapter = HTTPAdapter(
            pool_connections=20, pool_maxsize=20, max_retries=retry, pool_block=True
        )

        session.mount("http://", adapter)
        session.mount("https://", adapter)
        return session

    def load_config_yml(self, config_file: str) -> None:
        with open(config_file, "r") as ymlfile:
            cfg = yaml.load(ymlfile, Loader=yaml.SafeLoader)
            # Check if "bibigrid" key is present in the loaded YAML
            if "bibigrid" not in cfg:
                # Optionally, you can log a message or take other actions here
                logger.info("Bibigrid configuration not found. Skipping.")
                return

            bibigrid_cfg = cfg["bibigrid"]
            if not bibigrid_cfg.get("activated", True):
                logger.info("Bibigrid Config available but deactivated. Skipping..")
                return
            self.activated = True
            self._BIBIGRID_HOST = bibigrid_cfg["host"]
            self._BIBIGRID_PORT = bibigrid_cfg["port"]
            self._BIBIGRID_USE_HTTPS = bibigrid_cfg.get("https", False)
            self._BIBIGRID_MODES = bibigrid_cfg["modes"]
            self._BIBIGRID_USE_MASTER_WITH_PUBLIC_IP = bibigrid_cfg.get(
                "use_master_with_public_ip", False
            )
            self._SUB_NETWORK = bibigrid_cfg.get("sub_network")

            self._BIBIGRID_LOCAL_DNS_LOOKUP = bibigrid_cfg.get("localDNSlookup", False)
            self._BIBIGRID_ANSIBLE_ROLES = bibigrid_cfg.get("ansibleGalaxyRoles", [])

            openstack_cfg = cfg["openstack"]
            self._NETWORK = openstack_cfg.get("network")

            if not self._SUB_NETWORK and not self._NETWORK:
                logger.info("No NETWORK or SUB_NETWORK provided for Bibigrid.")
                return
            self._GATEWAY_IP = (
                openstack_cfg.get("internal_gateway_ip") or openstack_cfg["gateway_ip"]
            )
            self._PORT_FUNCTION = openstack_cfg["ssh_port_calculation"]
            self._PRODUCTION = cfg.get("production", True)

            protocol = "https" if self._BIBIGRID_USE_HTTPS else "http"
            self._BIBIGRID_EP = (
                f"{protocol}://{self._BIBIGRID_HOST}:{self._BIBIGRID_PORT}"
            )

            logger.info("Config loaded: Bibigrid")

    def get_cluster_log(self, cluster_id: str) -> ClusterLog:
        logger.info(f"Get Cluster {cluster_id} logs...")

        request_url = f"{self._BIBIGRID_EP}/bibigrid/log/{cluster_id}"

        try:
            response = self.session.get(url=request_url)
            response.raise_for_status()  # Raise an exception for HTTP errors (4xx and 5xx)
            json_resp = response.json(strict=False)

            return ClusterLog(
                cluster_id=cluster_id,
                message=json_resp["message"],
                log=json_resp["log"],
            )

        except requests.RequestException as e:
            logger.exception("Error while getting Cluster status")
            return {"error": str(e)}

    def get_cluster_supported_ubuntu_os_versions(self) -> list[str]:
        """
        Retrieves the supported Ubuntu OS versions for cluster nodes.

        Returns:
            list[str]: A list of supported Ubuntu OS versions.
        """

        logger.info("Get Cluster Node requirements")

        request_url = f"{self._BIBIGRID_EP}/bibigrid/requirements"

        try:
            response = self.session.get(url=request_url, timeout=DEFAULT_TIMEOUT)
            response.raise_for_status()  # Raise an exception for bad status codes
        except requests.RequestException as e:
            logger.error(f"Failed to retrieve node requirements: {e}")
            return []

        response_content = response.json()
        os_versions = (
            response_content.get("cloud_node_requirements", {})
            .get("os_distro", {})
            .get("ubuntu", {})
            .get("os_versions", [])
        )

        logger.info(f"Supported Ubuntu OS versions: {os_versions}")
        return os_versions

    def get_cluster_state(self, cluster_id: str) -> ClusterInfo:
        logger.info(f"Get Cluster state from {cluster_id}")
        request_url = f"{self._BIBIGRID_EP}/bibigrid/state/{cluster_id}"
        response = self.session.get(url=request_url, timeout=DEFAULT_TIMEOUT)
        response.raise_for_status()

        if response.status_code == 200:
            response_content = response.json()
            return ClusterState(**response_content)
        else:
            raise ClusterNotFoundException(message=f"Cluster {cluster_id} not found!")

    def get_cluster_info(self, cluster_id: str) -> ClusterInfo:
        logger.info(f"Get Cluster info from {cluster_id}")
        request_url = f"{self._BIBIGRID_EP}/bibigrid/info/{cluster_id}"
        response = self.session.post(url=request_url, timeout=DEFAULT_TIMEOUT)

        if response.status_code == 200:
            response_content = response.json()
            return ClusterInfo(
                message=response_content["message"],
                cluster_id=cluster_id,
                ready=response_content["ready"],
            )
        else:
            raise ClusterNotFoundException(message=f"Cluster {cluster_id} not found!")

    def is_healthy(self) -> bool:
        if not self._BIBIGRID_EP:
            return False
        request_url = f"{self._BIBIGRID_EP}/bibigrid/requirements"

        try:
            response = self.session.get(url=request_url, timeout=DEFAULT_TIMEOUT)
            response.raise_for_status()
            return response.status_code == 200
        except Exception:
            return False

    def terminate_cluster(self, cluster_id: str) -> dict[str, str]:
        # TODO only needs specific config keywoards
        logger.info(f"Terminate cluster: {cluster_id}")
        response: dict[str, str] = self.session.delete(
            url=f"{self._BIBIGRID_EP}/bibigrid/terminate/{cluster_id}",
            timeout=DEFAULT_TIMEOUT,
        ).json()
        logger.info(response)
        return response

    def start_cluster(
        self,
        public_keys: list[str],
        master_instance: ClusterInstance,
        worker_instances: list[ClusterInstance],
        metadata: ClusterInstanceMetadata = None,
        metadata_token: str = None,
        metadata_endpoint: str = None,
        cluster_name: str = None,
        pulsar_broker: str = None,
    ) -> ClusterMessage:
        master_volumes = master_instance.volumes if master_instance.volumes else []
        logger.info(
            f"Start Cluster:\n\tmaster_instance: {master_instance}\n\tworker_instances:{worker_instances}"
        )
        # Prepare worker instances in the required format

        worker_config = []
        for wk in worker_instances:
            logger.info(wk)
            worker_volumes = wk.volumes if wk.volumes else []
            config = vars(
                wk
            ).copy()  # create a copy to avoid modifying the original object
            config["onDemand"] = False
            config["volumes"] = [
                {
                    "id": vol.openstack_id if vol.openstack_id else None,
                    "size": vol.size,
                    "mountPoint": vol.mount_path,
                    **(
                        {"exists": True} if vol.exists else {"permanent": vol.permanent}
                    ),
                }
                for vol in worker_volumes
            ]

            worker_config.append(config)

        user_roles = self._build_user_roles(
            master_instance=master_instance,
            metadata_token=metadata_token,
            metadata_endpoint=metadata_endpoint,
            cluster_name=cluster_name,
            pulsar_broker=pulsar_broker,
        )

        # Create configuration matching the required YAML structure
        body = [
            {
                "infrastructure": "openstack",
                "cloud": "openstack",
                "sshTimeout": 60,
                "useMasterAsCompute": False,
                "useMasterWithPublicIp": self._BIBIGRID_USE_MASTER_WITH_PUBLIC_IP,
                "dontUploadCredentials": True,
                "noAllPartition": True,
                "gateway": {
                    "ip": self._GATEWAY_IP,
                    "portFunction": self._PORT_FUNCTION,
                },
                "userRoles": user_roles,
                "masterInstance": {
                    "type": master_instance.type,
                    "image": master_instance.image,
                    **(
                        {
                            "volumes": [
                                {
                                    "id": (
                                        vol.openstack_id if vol.openstack_id else None
                                    ),
                                    "size": vol.size,
                                    "mountPoint": vol.mount_path,
                                    **(
                                        {"exists": True}
                                        if vol.exists
                                        else {"permanent": vol.permanent}
                                    ),
                                }
                                for vol in master_volumes
                            ]
                        }
                    ),
                },
                "nfs": True,
                "workerInstances": worker_config,
                "sshUser": "ubuntu",
                "subnet": self._SUB_NETWORK if self._SUB_NETWORK else "",
                "network": (
                    self._NETWORK if self._NETWORK and not self._SUB_NETWORK else ""
                ),
                "waitForServices": ["de.NBI_Bielefeld_environment.service"],
                "sshPublicKeys": public_keys,
                "securityGroups": [self._DEFAULT_SECURITY_GROUP_NAME],
                "meta": vars(metadata) if metadata else {},
            }
        ]
        full_body = {"configurations": body}
        response: dict[str, str] = self.session.post(
            url=self._BIBIGRID_EP + "/bibigrid/create",
            timeout=DEFAULT_TIMEOUT,
            json=full_body,
        ).json()

        logger.info(response)
        return ClusterMessage(
            cluster_id=response["cluster_id"], message=response["message"]
        )

    def _build_user_roles(
        self,
        master_instance: ClusterInstance,
        metadata_token: str = None,
        metadata_endpoint: str = None,
        cluster_name: str = None,
        pulsar_broker: str = None,
    ) -> list[dict]:
        """Assemble the ``userRoles`` list for a cluster create.

        Starts from the always-present SimpleVM metadata role, then extends the
        list with any additional roles that apply to this cluster. Each optional
        role has its own ``_extend_with_<role>_roles`` method, so adding a new
        role later only means adding one more ``_extend_*`` call here.
        """
        user_roles = [
            {
                "hosts": ["master"],
                "roles": [{"name": "simplevm_metadata"}],
                "vars": {
                    "simplevm_metadata_token": metadata_token,
                    "simplevm_metadata_info_endpoint": metadata_endpoint,
                },
            }
        ]

        self._extend_with_pulsar_roles(
            user_roles,
            master_instance=master_instance,
            cluster_name=cluster_name,
            pulsar_broker=pulsar_broker,
        )

        return user_roles

    def _extend_with_pulsar_roles(
        self,
        user_roles: list[dict],
        master_instance: ClusterInstance,
        cluster_name: str = None,
        pulsar_broker: str = None,
    ) -> None:
        """Extend ``user_roles`` with the Pulsar BYOC roles if this is a Pulsar
        cluster (mutates ``user_roles`` in place).

        The Pulsar roles are one entry for the master/pulsar host and one for
        the workers, wired to an autogenerated RabbitMQ account.
        """
        if not self._is_pulsar_cluster(master_instance):
            return

        pulsar_roles, pulsar_mq_user = self._build_pulsar_role_entries(
            cluster_name, pulsar_broker=pulsar_broker
        )
        logger.info(
            f"Pulsar cluster detected (master image "
            f"'{master_instance.image}'); adding pulsar userRoles with "
            f"autogenerated RabbitMQ user '{pulsar_mq_user}'."
        )
        user_roles.extend(pulsar_roles)

    def _is_pulsar_cluster(self, master_instance: ClusterInstance) -> bool:
        """TESTING-PHASE HEURISTIC: treat any cluster whose master image name
        contains "pulsar" (case-insensitive) as a Pulsar BYOC cluster. Replace
        with an explicit flag/tag once testing is over.
        """
        return "pulsar" in master_instance.image.lower()

    def _build_pulsar_role_entries(
        self, cluster_name: str, pulsar_broker: str = None
    ) -> tuple[list[dict], str]:
        """Build the Pulsar BYOC userRoles entries (one for the master/pulsar
        host, one for the workers) and the RabbitMQ account they are wired to.

        The RabbitMQ account is derived from the (unique) cluster name so each
        cluster gets its own account; the username is sanitized to satisfy the
        Galaxy BYOC rules (see ``sanitize_pulsar_mq_username``) and the password
        is a 64-char hex secret. The user enters this account in the Galaxy BYOC
        form (from the byoc-secrets.yml summary). The username is deterministic
        from the cluster name; the broker is validated strictly.

        The broker portion (host:port + vhost) defaults to the usegalaxy.eu
        broker (``mq.galaxyproject.eu:5671//pulsar/``) but can be overridden via
        ``pulsar_broker`` so the full message-queue URL is built against a
        different broker/vhost.

        Returns ``(pulsar_role_entries, pulsar_mq_user)``.
        """
        # RabbitMQ username derived from the cluster name, sanitized to satisfy
        # the Galaxy BYOC rules (no '-', no '__', no trailing '_'/'_boyc',
        # 3-32 chars, [a-z0-9_] only).
        pulsar_mq_user = sanitize_pulsar_mq_username(cluster_name)
        # Password: 64 hex chars ([0-9a-f] only, i.e. letters+digits, no
        # special chars), within the Galaxy BYOC 10-128 range.
        pulsar_mq_password = secrets.token_hex(32)
        # Broker portion (host:port + vhost) the user enters into the Galaxy
        # BYOC form; defaults to the usegalaxy.eu broker. Validated strictly;
        # an invalid broker fails cluster creation (fail fast). The full URL is
        # pyamqp://<user>:<pass>@<broker><user>?ssl=1.
        broker = validate_pulsar_broker(pulsar_broker or DEFAULT_PULSAR_BROKER)
        pulsar_mq_url = (
            f"pyamqp://{pulsar_mq_user}:{pulsar_mq_password}"
            f"@{broker}{pulsar_mq_user}?ssl=1"
        )
        pulsar_vars = {
            "pulsar_scheduler": "slurm",
            "pulsar_connection": "mq",
            "pulsar_message_queue_url": pulsar_mq_url,
        }
        pulsar_roles = [
            {"hosts": ["master"], "roles": [{"name": "pulsar"}], "vars": pulsar_vars},
            {
                "hosts": ["workers"],
                "roles": [{"name": "pulsar"}],
                "vars": pulsar_vars,
            },
        ]
        return pulsar_roles, pulsar_mq_user
