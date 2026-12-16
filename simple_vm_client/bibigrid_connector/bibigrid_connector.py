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
        cluster gets its own account: ``<name>.lower() + "-pulsar"``. The user
        enters this account in the Galaxy BYOC form (from the byoc-secrets.yml
        summary). Only the password is a real secret (mq mode); the username is
        deterministic from the cluster name. Falls back to a generated name if
        the caller did not supply one.

        The broker portion (host:port + vhost) defaults to the usegalaxy.eu
        broker (``mq.galaxyproject.eu:5671//pulsar/``) but can be overridden via
        ``pulsar_broker`` so the full message-queue URL is built against a
        different broker/vhost.

        Returns ``(pulsar_role_entries, pulsar_mq_user)``.
        """
        base = (cluster_name or f"simplevm_{secrets.token_hex(4)}").lower()
        pulsar_mq_user = f"{base}-pulsar"
        # Alphanumerical (the Galaxy BYOC form requires "alphanumerical, at
        # least 10 characters"). token_hex -> 32 hex chars (0-9a-f).
        pulsar_mq_password = secrets.token_hex(16)
        # Broker portion (host:port + vhost) the user enters into the Galaxy
        # BYOC form; defaults to the usegalaxy.eu broker. The full URL is
        # pyamqp://<user>:<pass>@<broker><user>?ssl=1.
        broker = pulsar_broker or DEFAULT_PULSAR_BROKER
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
