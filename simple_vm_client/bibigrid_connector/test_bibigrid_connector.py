import os
import tempfile
import unittest
from unittest.mock import MagicMock, Mock, patch

import requests

from simple_vm_client.bibigrid_connector.bibigrid_connector import BibigridConnector
from simple_vm_client.ttypes import (
    ClusterInfo,
    ClusterInstance,
    ClusterInstanceMetadata,
    ClusterMessage,
    ClusterState,
    ClusterVolume,
)

HOST = "example.com"
PORT = 8080
HTTPS = True
MODES = ["mode1", "mode2"]
MASTER_WITH_PUBLIC_IP = False
LOCAL_DNS_LOOKUP = False
NETWORK = "my_network"
SUB_NETWORK = "my_sub_network"
PRODUCTION = True
DEFAULT_CLUSTER_INFO = ClusterInfo(
    message="fake_message",
    cluster_id="fake_cluster_id",
    ready=False,
)
DEFAULT_WORKER_INSTANCES = [
    ClusterInstance(image="worker_flavor", type="worker_flavor", volumes=[])
]
GATEWAY_IP = "192.168.0.1"
INTERNAL_GATEWAY_IP = "192.168.0.2"
METADATA = ClusterInstanceMetadata(user_id="123", project_id="345", project_name="TEST")
SHARED_VOLUME = ClusterVolume(
    openstack_id="abcd",
    exists=True,
    size=50,
    type="ext4",
    mount_path="/vol/spool",
)
DEFAULT_MASTER_INSTANCE = ClusterInstance(
    image="master_image", type="master_flavor", volumes=[SHARED_VOLUME]
)

PORT_FUNCTION = "30000 + 256 * oct3 + oct4"

HEADERS = {"Content-Type": "application/json"}
DEFAULT_TIMEOUT = (5, 30)


class TestBibigridConnector(unittest.TestCase):
    @patch(
        "simple_vm_client.bibigrid_connector.bibigrid_connector.BibigridConnector.is_healthy"
    )
    def setUp(self, mock_is_healthy):
        self.fake_config = f"""
         bibigrid:
           host: {HOST}
           port: {PORT}
           https: {HTTPS}
           modes: {MODES}
           use_master_with_public_ip: {MASTER_WITH_PUBLIC_IP}
           localDNSlookup: {LOCAL_DNS_LOOKUP}
           sub_network: {SUB_NETWORK}

           ansibleGalaxyRoles:
             - role1
             - role2

         openstack:
           network: {NETWORK}
           gateway_ip: {GATEWAY_IP}
           internal_gateway_ip: {INTERNAL_GATEWAY_IP}
           ssh_port_calculation: {PORT_FUNCTION}
           udp_port_calculation: {PORT_FUNCTION}

         production: {PRODUCTION}
         """
        self.fake_config_file = tempfile.NamedTemporaryFile(
            mode="w+", suffix=".yml", delete=False
        )
        self.fake_config_file.write(self.fake_config)
        self.fake_config_file.close()
        mock_is_healthy.return_value = True
        self.connector = BibigridConnector(config_file=self.fake_config_file.name)

    def tearDown(self):
        # Clean up: Remove the temporary file
        os.remove(self.fake_config_file.name)

    @patch(
        "simple_vm_client.bibigrid_connector.bibigrid_connector.BibigridConnector.is_healthy"
    )
    def test_load_config_yml(self, mock_is_healthy):
        # Instantiate BibigridConnector with the fake config
        self.connector.load_config_yml(self.fake_config_file.name)
        self.assertEqual(self.connector._BIBIGRID_HOST, HOST)
        self.assertEqual(self.connector._BIBIGRID_PORT, PORT)
        self.assertEqual(self.connector._BIBIGRID_USE_HTTPS, HTTPS)
        self.assertEqual(self.connector._BIBIGRID_MODES, MODES)
        self.assertEqual(self.connector._GATEWAY_IP, INTERNAL_GATEWAY_IP),
        self.assertEqual(self.connector._PORT_FUNCTION, PORT_FUNCTION)
        self.assertEqual(
            self.connector._BIBIGRID_USE_MASTER_WITH_PUBLIC_IP, MASTER_WITH_PUBLIC_IP
        )
        self.assertEqual(self.connector._BIBIGRID_LOCAL_DNS_LOOKUP, LOCAL_DNS_LOOKUP)
        self.assertEqual(self.connector._BIBIGRID_ANSIBLE_ROLES, ["role1", "role2"])
        self.assertEqual(self.connector._NETWORK, NETWORK)
        self.assertEqual(self.connector._SUB_NETWORK, SUB_NETWORK)
        self.assertEqual(self.connector._PRODUCTION, PRODUCTION)

        # Check the generated URLs

        self.assertEqual(self.connector._BIBIGRID_EP, "https://example.com:8080")

    @patch("simple_vm_client.bibigrid_connector.bibigrid_connector.logger.info")
    def test_is_healthy_when_url_not_set(self, mock_logger_info):
        # Arrange
        self.connector._BIBIGRID_EP = ""

        # Act
        result = self.connector.is_healthy()

        self.assertFalse(result)

    @patch(
        "simple_vm_client.bibigrid_connector.bibigrid_connector.requests.Session.get"
    )
    def test_is_healthy_when_request_succeeds(self, mock_get):
        # Arrange
        mock_get.return_value = Mock(status_code=200)

        # Act
        result = self.connector.is_healthy()

        # Assert
        self.assertTrue(result)
        mock_get.assert_called_once_with(
            url=f"{self.connector._BIBIGRID_EP}/bibigrid/requirements",
            timeout=DEFAULT_TIMEOUT,
        )

    @patch(
        "simple_vm_client.bibigrid_connector.bibigrid_connector.requests.Session.get"
    )
    def test_is_healthy_when_request_wrong_status_code(
        self,
        mock_get,
    ):
        # Arrange
        mock_get.return_value = Mock(status_code=500)

        # Act
        result = self.connector.is_healthy()

        # Assert
        self.assertFalse(result)
        mock_get.assert_called_once_with(
            url=f"{self.connector._BIBIGRID_EP}/bibigrid/requirements",
            timeout=DEFAULT_TIMEOUT,
        )

    @patch(
        "simple_vm_client.bibigrid_connector.bibigrid_connector.requests.Session.get"
    )
    def test_is_healthy_when_request_exception(self, mock_get):
        # Arrange
        mock_get.side_effect = requests.RequestException("Could not connect")

        # Act
        result = self.connector.is_healthy()

        # Assert
        self.assertFalse(result)
        mock_get.assert_called_once_with(
            url=f"{self.connector._BIBIGRID_EP}/bibigrid/requirements",
            timeout=DEFAULT_TIMEOUT,
        )

    @patch(
        "simple_vm_client.bibigrid_connector.bibigrid_connector.requests.Session.delete"
    )
    @patch("simple_vm_client.bibigrid_connector.bibigrid_connector.logger.info")
    def test_terminate_cluster(self, mock_logger_info, mock_delete):
        # Arrange
        cluster_id = "fake_cluster_id"

        expected_url = f"{self.connector._BIBIGRID_EP}/bibigrid/terminate/{cluster_id}"
        expected_response = {"fake_key": "fake_value"}

        mock_delete.return_value = MagicMock(json=lambda: expected_response)

        # Act
        result = self.connector.terminate_cluster(cluster_id)

        # Assert
        mock_delete.assert_called_once_with(url=expected_url, timeout=DEFAULT_TIMEOUT)
        mock_logger_info.assert_any_call(f"Terminate cluster: {cluster_id}")
        mock_logger_info.assert_any_call(expected_response)
        self.assertEqual(result, expected_response)

    @patch(
        "simple_vm_client.bibigrid_connector.bibigrid_connector.requests.Session.post"
    )
    @patch("simple_vm_client.bibigrid_connector.bibigrid_connector.logger.info")
    def test_start_cluster(self, mock_logger_info, mock_post):
        public_key = "fake_public_key"
        metadata_token = "fake_token"
        metadata_endpoint = "http://fake_endpoint"

        # Mock the response from the requests.post call
        mock_post.return_value.json.return_value = {
            "cluster_id": "123",
            "message": "started",
        }

        # Call the method to test
        result = self.connector.start_cluster(
            public_keys=[public_key],
            master_instance=DEFAULT_MASTER_INSTANCE,
            worker_instances=DEFAULT_WORKER_INSTANCES,
            metadata=METADATA,
            metadata_token=metadata_token,
            metadata_endpoint=metadata_endpoint,
        )
        wI = []
        for wk in DEFAULT_WORKER_INSTANCES:
            wkvars = vars(wk)
            wkvars.update({"onDemand": False})

            wI.append(wkvars)

        master_instance = vars(DEFAULT_MASTER_INSTANCE)
        master_instance.update(
            {
                "volumes": [
                    {
                        "id": SHARED_VOLUME.openstack_id,
                        "size": SHARED_VOLUME.size,
                        "mountPoint": SHARED_VOLUME.mount_path,
                        "exists": SHARED_VOLUME.exists,
                    }
                ]
            }
        )

        body = [
            {
                "infrastructure": "openstack",
                "cloud": "openstack",
                "sshTimeout": 60,
                "useMasterAsCompute": False,
                "useMasterWithPublicIp": False,
                "dontUploadCredentials": True,
                "noAllPartition": True,
                "gateway": {"ip": INTERNAL_GATEWAY_IP, "portFunction": PORT_FUNCTION},
                "userRoles": [
                    {
                        "hosts": ["master"],
                        "roles": [{"name": "simplevm_metadata"}],
                        "vars": {
                            "simplevm_metadata_token": metadata_token,
                            "simplevm_metadata_info_endpoint": metadata_endpoint,
                        },
                    }
                ],
                "masterInstance": {
                    "type": master_instance["type"],
                    "image": master_instance["image"],
                    "volumes": master_instance["volumes"],
                },
                "nfs": True,
                "workerInstances": wI,
                "sshUser": "ubuntu",
                "subnet": self.connector._SUB_NETWORK,
                "network": "",
                "waitForServices": ["de.NBI_Bielefeld_environment.service"],
                "sshPublicKeys": [public_key],
                "securityGroups": ["defaultSimpleVM"],
                "meta": vars(METADATA),
            }
        ]
        full_body = {"configurations": body}

        # Assertions
        mock_post.assert_called_once_with(
            url=self.connector._BIBIGRID_EP + "/bibigrid/create",
            json=full_body,
            timeout=DEFAULT_TIMEOUT,
        )

        self.assertEqual(result, ClusterMessage(cluster_id="123", message="started"))

    def test_is_pulsar_cluster(self):
        pulsar_master = ClusterInstance(image="pulsar-master", type="flavor", volumes=[])
        non_pulsar_master = ClusterInstance(
            image="master_image", type="flavor", volumes=[]
        )
        case_insensitive = ClusterInstance(image="MyPulsarImage", type="flavor", volumes=[])

        self.assertTrue(self.connector._is_pulsar_cluster(pulsar_master))
        self.assertFalse(self.connector._is_pulsar_cluster(non_pulsar_master))
        self.assertTrue(self.connector._is_pulsar_cluster(case_insensitive))

    def test_build_user_roles_non_pulsar(self):
        # A non-pulsar cluster gets only the always-present metadata role.
        master = ClusterInstance(image="master_image", type="flavor", volumes=[])
        roles = self.connector._build_user_roles(
            master_instance=master,
            metadata_token="tok",
            metadata_endpoint="http://ep",
        )
        self.assertEqual(len(roles), 1)
        self.assertEqual(roles[0]["roles"], [{"name": "simplevm_metadata"}])
        self.assertEqual(roles[0]["hosts"], ["master"])

    def test_build_user_roles_pulsar(self):
        # A pulsar cluster gets the metadata role plus the pulsar roles
        # (master + workers) = 3 entries.
        master = ClusterInstance(image="pulsar-master", type="flavor", volumes=[])
        roles = self.connector._build_user_roles(
            master_instance=master,
            metadata_token="tok",
            metadata_endpoint="http://ep",
            cluster_name="BoilingAnteaterCluster_100",
        )
        self.assertEqual(len(roles), 3)
        self.assertEqual(roles[0]["roles"], [{"name": "simplevm_metadata"}])
        self.assertEqual(roles[1]["roles"], [{"name": "pulsar"}])
        self.assertEqual(roles[1]["hosts"], ["master"])
        self.assertEqual(roles[2]["roles"], [{"name": "pulsar"}])
        self.assertEqual(roles[2]["hosts"], ["workers"])

    def test_extend_with_pulsar_roles_noop_for_non_pulsar(self):
        # The extend is a no-op (and mutates nothing) for a non-pulsar cluster.
        master = ClusterInstance(image="master_image", type="flavor", volumes=[])
        user_roles = [{"hosts": ["master"], "roles": [{"name": "simplevm_metadata"}]}]
        self.connector._extend_with_pulsar_roles(user_roles, master)
        self.assertEqual(len(user_roles), 1)

    def test_build_pulsar_role_entries(self):
        pulsar_roles, pulsar_mq_user = self.connector._build_pulsar_role_entries(
            "BoilingAnteaterCluster_100"
        )

        # One entry for the master/pulsar host, one for the workers.
        self.assertEqual(len(pulsar_roles), 2)
        self.assertEqual(pulsar_roles[0]["hosts"], ["master"])
        self.assertEqual(pulsar_roles[1]["hosts"], ["workers"])
        for role in pulsar_roles:
            self.assertEqual(role["roles"], [{"name": "pulsar"}])

        # The RabbitMQ username is derived from the cluster name and sanitized
        # to the Galaxy BYOC rules: lower-cased, [a-z0-9_] only, no '-'.
        self.assertEqual(pulsar_mq_user, "boilinganteatercluster_100")
        self.assertNotIn("-", pulsar_mq_user)

        # Both entries share the same vars; the URL embeds the derived user and
        # the /pulsar/<user> vhost, and the connection mode is "mq".
        master_vars = pulsar_roles[0]["vars"]
        worker_vars = pulsar_roles[1]["vars"]
        self.assertEqual(master_vars, worker_vars)
        self.assertEqual(master_vars["pulsar_scheduler"], "slurm")
        self.assertEqual(master_vars["pulsar_connection"], "mq")
        url = master_vars["pulsar_message_queue_url"]
        self.assertTrue(url.startswith("pyamqp://"))
        self.assertIn(f"{pulsar_mq_user}:", url)  # <user>:<pass>@host
        self.assertIn("//pulsar/" + pulsar_mq_user, url)  # vhost
        self.assertTrue(url.endswith("?ssl=1"))

    def test_build_pulsar_role_entries_falls_back_to_generated_name(self):
        # No cluster name supplied -> a generated hex base is used; the username
        # must be 3-32 chars of [a-z0-9_] with no '-'.
        pulsar_roles, pulsar_mq_user = self.connector._build_pulsar_role_entries(None)
        self.assertEqual(len(pulsar_roles), 2)
        self.assertNotIn("-", pulsar_mq_user)
        self.assertTrue(3 <= len(pulsar_mq_user) <= 32)
        import re

        self.assertRegex(pulsar_mq_user, r"^[a-z0-9_]+$")

    def test_build_pulsar_role_entries_default_broker(self):
        # With no override, the URL uses the default usegalaxy.eu broker.
        pulsar_roles, pulsar_mq_user = self.connector._build_pulsar_role_entries(
            "BoilingAnteaterCluster_100"
        )
        url = pulsar_roles[0]["vars"]["pulsar_message_queue_url"]
        self.assertIn("@mq.galaxyproject.eu:5671//pulsar/" + pulsar_mq_user, url)

    def test_build_pulsar_role_entries_broker_override(self):
        # An override replaces the default broker portion (host:port//vhost).
        pulsar_roles, pulsar_mq_user = self.connector._build_pulsar_role_entries(
            "BoilingAnteaterCluster_100",
            pulsar_broker="my-broker.example.org:5671//myvhost/",
        )
        url = pulsar_roles[0]["vars"]["pulsar_message_queue_url"]
        # The override is used verbatim as the broker portion; the default is
        # absent.
        self.assertIn("@my-broker.example.org:5671//myvhost/" + pulsar_mq_user, url)
        self.assertNotIn("mq.galaxyproject.eu", url)
        self.assertTrue(url.startswith("pyamqp://"))
        self.assertTrue(url.endswith("?ssl=1"))

    def test_build_pulsar_role_entries_password_is_64_hex_chars(self):
        # Password is a 64-char hex secret ([0-9a-f] only, no special chars).
        pulsar_roles, _ = self.connector._build_pulsar_role_entries(
            "BoilingAnteaterCluster_100"
        )
        url = pulsar_roles[0]["vars"]["pulsar_message_queue_url"]
        password = url.split("://", 1)[1].split("@", 1)[0].split(":", 1)[1]
        self.assertEqual(len(password), 64)
        import re

        self.assertRegex(password, r"^[0-9a-f]+$")

    def test_sanitize_pulsar_mq_username_rules(self):
        from simple_vm_client.bibigrid_connector.bibigrid_connector import (
            sanitize_pulsar_mq_username as s,
        )

        # No '-', no '__', 3-32 chars, [a-z0-9_] only.
        for name in [
            "BoilingAnteaterCluster_100",
            "my-cluster",
            "AB-CD___EF",
            "x_boyc",
            "a",
            "toolongname_toolongname_toolongname_toolong",
        ]:
            user = s(name)
            self.assertNotIn("-", user)
            self.assertNotIn("__", user)
            self.assertNotIn(" ", user)
            self.assertTrue(user.endswith("_") is False)
            self.assertFalse(user.endswith("_boyc"))
            self.assertTrue(3 <= len(user) <= 32)
            import re

            self.assertRegex(user, r"^[a-z0-9_]+$")

    def test_validate_pulsar_broker_accepts_valid(self):
        from simple_vm_client.bibigrid_connector.bibigrid_connector import (
            DEFAULT_PULSAR_BROKER,
            validate_pulsar_broker as v,
        )

        self.assertEqual(v(DEFAULT_PULSAR_BROKER), DEFAULT_PULSAR_BROKER)
        self.assertEqual(v("my-broker.example.org:5671//myvhost/"), "my-broker.example.org:5671//myvhost/")
        self.assertEqual(v("10.0.0.5:5671//pulsar"), "10.0.0.5:5671//pulsar")
        # Empty vhost = the RabbitMQ default vhost '/'; allowed.
        self.assertEqual(v("mq.galaxyproject.eu:5671//"), "mq.galaxyproject.eu:5671//")
        # Multi-segment + URI-safe special chars.
        self.assertEqual(v("host:5671//a/b"), "host:5671//a/b")
        self.assertEqual(v("host:5671//a-b_c.d~e"), "host:5671//a-b_c.d~e")

    def test_validate_pulsar_broker_rejects_invalid(self):
        from simple_vm_client.bibigrid_connector.bibigrid_connector import (
            validate_pulsar_broker as v,
        )

        for bad in [
            "",
            "host",
            "host:5671",
            "host:port//vh",
            "host:99999//vh",
            "host:5671//a//b",
            "host:5671///x",
            "host :5671//vh",
            "host:5671//a b",
            "host:5671//a!b",
            "host:5671//a(b)",
            "host:5671//aöb",
            "mq.galaxyproject.eu:5671//pulsar/----91919ööö(((()))3737373/!!!",
        ]:
            with self.assertRaises(ValueError):
                v(bad)

    @patch(
        "simple_vm_client.bibigrid_connector.bibigrid_connector.requests.Session.get"
    )
    def test_get_cluster_state(self, mock_requests_get):
        # Arrange
        cluster_id = "123"

        # Mock the response from requests.get
        response_data = vars(
            ClusterState(
                cluster_id=cluster_id,
                message="test",
                state="tmp",
                ssh_user="ubuntu",
                floating_ip=None,
                last_changed=None,
            )
        )
        mock_response = MagicMock()
        mock_response.json.return_value = response_data
        mock_response.raise_for_status.return_value = None
        mock_requests_get.return_value = mock_response
        mock_requests_get.return_value.status_code = 200

        # Act
        result = self.connector.get_cluster_state(cluster_id)

        # Assert
        mock_requests_get.assert_called_once_with(
            url=f"{self.connector._BIBIGRID_EP}/bibigrid/state/{cluster_id}",
            timeout=DEFAULT_TIMEOUT,
        )
        mock_response.json.assert_called_once()
        mock_response.raise_for_status.assert_called_once()
        self.assertEqual(result, ClusterState(**response_data))
