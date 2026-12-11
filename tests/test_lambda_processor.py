import os
import json
import unittest
from unittest.mock import Mock, patch

from moto import mock_aws
from lambda_local.context import Context

from keycloak import KeycloakAdmin

import lambda_processor
from actionnetwork_activist_sync.actionnetwork import ActionNetwork
from actionnetwork_activist_sync.keycloak import KeycloakService
from actionnetwork_activist_sync.osdi import Person
from actionnetwork_activist_sync.state_model import State

os.environ['ENVIRONMENT'] = 'TEST'
os.environ['LOG_LEVEL'] = 'CRITICAL'
os.environ['DRY_RUN'] = '1'
os.environ['ACTIONNETWORK_API_KEY'] = 'X'
os.environ['AWS_DEFAULT_REGION'] = 'us-east-1'

@mock_aws
class TestProcessor(unittest.TestCase):

    def setUp(self) -> None:
        State.create_table(billing_mode='PAY_PER_REQUEST')

    def tearDown(self) -> None:
        State.delete_table()

    def test_create_new_member(self):
        self.create_karl_state()

        mock_an = Mock(ActionNetwork)
        mock_an.get_people_by_email = Mock(return_value=[])
        lambda_processor.get_actionnetwork = lambda a: mock_an

        mock_keycloak = Mock(KeycloakService)
        mock_keycloak.get_user_by_email = Mock(return_value=None)
        lambda_processor.get_keycloak = lambda: mock_keycloak

        event = {
            'batch': '202101',
            'ingested_rows': 1
        }

        result = lambda_processor.lambda_handler(event, Context(5))
        self.assertEqual(result['new_members'], 1)
        self.assertEqual(result['updated_members'], 0)
        self.assertFalse(result['hasMore'])
        mock_keycloak.create_user.assert_called()

    def test_update_existing_member(self):
        self.create_karl_state()

        event = {
            'batch': '202101',
            'ingested_rows': 1
        }

        karl =  self.get_karl_person()

        mock_an = Mock(ActionNetwork)
        mock_an.get_people_by_email = Mock(return_value=[karl])
        lambda_processor.get_actionnetwork = lambda a: mock_an

        mock_keycloak = Mock(KeycloakService)
        mock_keycloak.get_user_by_email = Mock(return_value={'id': 1})
        lambda_processor.get_keycloak = lambda: mock_keycloak

        result = lambda_processor.lambda_handler(event, Context(5))
        self.assertEqual(result['new_members'], 0)
        self.assertEqual(result['updated_members'], 1)
        self.assertFalse(result['hasMore'])
        mock_keycloak.update_user.assert_called()

    def test_has_more(self):
        lambda_processor.BATCH_SIZE = 1

        self.create_karl_state()
        self.create_friedrich_state()

        event = {
            'batch': '202101',
            'ingested_rows': 2
        }

        karl = self.get_karl_person()

        mock_an = Mock(ActionNetwork)
        mock_an.get_people_by_email = Mock(return_value=[karl])
        lambda_processor.get_actionnetwork = lambda a: mock_an

        mock_keycloak = Mock(KeycloakService)
        lambda_processor.get_keycloak = lambda: mock_keycloak

        result = lambda_processor.lambda_handler(event, Context(5))
        self.assertTrue(result['hasMore'])

    def test_counts_go_up(self):
        lambda_processor.BATCH_SIZE = 1

        self.create_karl_state()
        self.create_friedrich_state()

        event = {
            'batch': '202101',
            'ingested_rows': 2
        }

        mock_an = Mock(ActionNetwork)
        mock_an.get_people_by_email = Mock(return_value=[self.get_karl_person()])
        lambda_processor.get_actionnetwork = lambda a: mock_an

        mock_keycloak = Mock(KeycloakService)
        lambda_processor.get_keycloak = lambda: mock_keycloak

        mock_an.get_people_by_email = Mock(return_value=[self.get_friedrich_person()])

        result = lambda_processor.lambda_handler(event, Context(5))
        self.assertEqual(result['updated_members'], 1)
        self.assertTrue(result['hasMore'])


        result2 = lambda_processor.lambda_handler(result, Context(5))
        self.assertEqual(result2['updated_members'], 2)
        self.assertFalse(result2['hasMore'])

    @patch('random.randint', return_value=9999)
    def test_create_new_member_username_exists_in_keycloak(self, mock_rand):
        lambda_processor.RETRY_DELAY = 0

        self.create_karl_state()

        mock_an = Mock(ActionNetwork)
        mock_an.get_people_by_email = Mock(return_value=[])
        mock_an.create_person = Mock()
        lambda_processor.get_actionnetwork = lambda a: mock_an

        mock_keycloak_admin = Mock(KeycloakAdmin)
        keycloak_service = KeycloakService(mock_keycloak_admin)
        keycloak_service.get_user_by_email = Mock(return_value=None)
        keycloak_service.check_username = Mock(side_effect=ValueError)
        lambda_processor.get_keycloak = lambda: keycloak_service

        event = {
            'batch': '202101',
            'ingested_rows': 1
        }

        result = lambda_processor.lambda_handler(event, Context(5))
        self.assertEqual(result['failed_members'], 1)
        self.assertEqual(State.get('202101', 'kmarx@marxists.org').status, State.FAILED)

    @patch('random.randint', return_value=9999)
    def test_update_existing_member_username_matches_email(self, mock_rand):
        lambda_processor.RETRY_DELAY = 0

        self.create_karl_state()

        event = {
            'batch': '202101',
            'ingested_rows': 1
        }

        karl =  self.get_karl_person()

        mock_an = Mock(ActionNetwork)
        mock_an.get_people_by_email = Mock(return_value=[karl])
        lambda_processor.get_actionnetwork = lambda a: mock_an

        mock_keycloak_admin = Mock(KeycloakAdmin)
        keycloak_service = KeycloakService(mock_keycloak_admin)
        keycloak_service.get_user_by_email = Mock(return_value={'id': 1, 'username': 'kmarx@marxists.org', 'email': 'kmarx@marxists.org'})
        keycloak_service.check_username = Mock()
        lambda_processor.get_keycloak = lambda: keycloak_service

        lambda_processor.lambda_handler(event, Context(5))
        mock_keycloak_admin.update_user.assert_called()
        self.assertEqual(
            mock_keycloak_admin.update_user.call_args.kwargs['payload']['username'],
            'KarlM9999')

    @patch('random.randint', return_value=9999)
    def test_update_existing_member_username_matches_email_new_username_taken(self, mock_rand):
        lambda_processor.RETRY_DELAY = 0

        self.create_karl_state()

        event = {
            'batch': '202101',
            'ingested_rows': 1
        }

        karl =  self.get_karl_person()

        mock_an = Mock(ActionNetwork)
        mock_an.get_people_by_email = Mock(return_value=[karl])
        lambda_processor.get_actionnetwork = lambda a: mock_an

        mock_keycloak_admin = Mock(KeycloakAdmin)
        keycloak_service = KeycloakService(mock_keycloak_admin)
        keycloak_service.get_user_by_email = Mock(return_value={'id': 1, 'username': 'kmarx@marxists.org', 'email': 'kmarx@marxists.org'})
        keycloak_service.check_username = Mock(side_effect=ValueError)
        lambda_processor.get_keycloak = lambda: keycloak_service

        result = lambda_processor.lambda_handler(event, Context(5))
        self.assertEqual(result['failed_members'], 1)
        self.assertEqual(State.get('202101', 'kmarx@marxists.org').status, State.FAILED)

    def test_failed_member_is_skipped(self):
        os.environ['DRY_RUN'] = '0'
        self.addCleanup(os.environ.__setitem__, 'DRY_RUN', '1')
        lambda_processor.RETRY_DELAY = 0
        lambda_processor.BATCH_SIZE = 200

        self.create_karl_state()
        self.create_friedrich_state()

        mock_an = Mock(ActionNetwork)
        mock_an.get_people_by_email = Mock(return_value=[])
        mock_an.create_person = Mock(side_effect=[ValueError] * 3 + [None])
        lambda_processor.get_actionnetwork = lambda a: mock_an

        mock_keycloak_admin = Mock(KeycloakAdmin)
        keycloak_service = KeycloakService(mock_keycloak_admin)
        keycloak_service.get_user_by_email = Mock(return_value=None)
        keycloak_service.check_username = Mock()
        lambda_processor.get_keycloak = lambda: keycloak_service

        event = {
            'batch': '202101',
            'ingested_rows': 2
        }

        result = lambda_processor.lambda_handler(event, Context(5))
        self.assertEqual(result['failed_members'], 1)
        self.assertFalse(result['hasMore'])
        self.assertEqual(State.get('202101', 'fengels@marxists.org').status, State.FAILED)
        self.assertEqual(State.get('202101', 'kmarx@marxists.org').status, State.PROCESSED)
        mock_keycloak_admin.create_user.assert_called_once()

    def test_stops_after_failures_in_a_row(self):
        lambda_processor.RETRY_DELAY = 0
        lambda_processor.BATCH_SIZE = 200
        lambda_processor.MAX_FAILURES_IN_A_ROW = 2
        self.addCleanup(setattr, lambda_processor, 'MAX_FAILURES_IN_A_ROW', 5)

        self.create_karl_state()
        self.create_friedrich_state()

        mock_an = Mock(ActionNetwork)
        mock_an.get_people_by_email = Mock(side_effect=ValueError)
        lambda_processor.get_actionnetwork = lambda a: mock_an

        mock_keycloak_admin = Mock(KeycloakAdmin)
        keycloak_service = KeycloakService(mock_keycloak_admin)
        lambda_processor.get_keycloak = lambda: keycloak_service

        event = {
            'batch': '202101',
            'ingested_rows': 2
        }

        with self.assertRaises(RuntimeError):
            lambda_processor.lambda_handler(event, Context(5))

        self.assertEqual(State.get('202101', 'fengels@marxists.org').status, State.UNPROCESSED)
        self.assertEqual(State.get('202101', 'kmarx@marxists.org').status, State.UNPROCESSED)

    def run_lapsed_karl(self, keycloak_user, groups=None, deactivate=False):
        self.create_karl_state(membership_status='Lapsed')

        mock_an = Mock(ActionNetwork)
        mock_an.get_people_by_email = Mock(return_value=[self.get_karl_person()])
        lambda_processor.get_actionnetwork = lambda a: mock_an

        mock_keycloak_admin = Mock(KeycloakAdmin)
        mock_keycloak_admin.get_user_groups = Mock(return_value=groups or [])
        keycloak_service = KeycloakService(mock_keycloak_admin)
        keycloak_service.get_user_by_email = Mock(return_value=keycloak_user)
        keycloak_service.check_username = Mock()
        lambda_processor.get_keycloak = lambda: keycloak_service

        if deactivate:
            os.environ['KEYCLOAK_DEACTIVATE_NON_MEMBERS'] = '1'
            self.addCleanup(os.environ.pop, 'KEYCLOAK_DEACTIVATE_NON_MEMBERS')

        lambda_processor.lambda_handler({'batch': '202101', 'ingested_rows': 1}, Context(5))
        return mock_keycloak_admin

    def karl_user(self, enabled=True):
        return {'id': 1, 'username': 'KarlM9999', 'email': 'kmarx@marxists.org', 'enabled': enabled}

    def test_non_member_gets_no_new_login(self):
        admin = self.run_lapsed_karl(None)
        admin.create_user.assert_not_called()

    def test_non_member_kept_active_until_switched_on(self):
        admin = self.run_lapsed_karl(self.karl_user())
        self.assertTrue(admin.update_user.call_args.kwargs['payload']['enabled'])

    def test_non_member_deactivated_when_switched_on(self):
        admin = self.run_lapsed_karl(self.karl_user(), deactivate=True)
        self.assertFalse(admin.update_user.call_args.kwargs['payload']['enabled'])
        admin.delete_user.assert_not_called()

    def test_non_member_in_keep_active_group_not_deactivated(self):
        admin = self.run_lapsed_karl(self.karl_user(), groups=[{'name': 'keep-active'}], deactivate=True)
        self.assertTrue(admin.update_user.call_args.kwargs['payload']['enabled'])

    def test_non_member_already_disabled_stays_disabled(self):
        admin = self.run_lapsed_karl(self.karl_user(enabled=False))
        self.assertFalse(admin.update_user.call_args.kwargs['payload']['enabled'])

    def test_member_is_reenabled(self):
        self.create_karl_state()

        mock_an = Mock(ActionNetwork)
        mock_an.get_people_by_email = Mock(return_value=[self.get_karl_person()])
        lambda_processor.get_actionnetwork = lambda a: mock_an

        mock_keycloak_admin = Mock(KeycloakAdmin)
        keycloak_service = KeycloakService(mock_keycloak_admin)
        keycloak_service.get_user_by_email = Mock(return_value=self.karl_user(enabled=False))
        lambda_processor.get_keycloak = lambda: keycloak_service

        lambda_processor.lambda_handler({'batch': '202101', 'ingested_rows': 1}, Context(5))
        self.assertTrue(mock_keycloak_admin.update_user.call_args.kwargs['payload']['enabled'])

    def create_karl_state(self, membership_status='Member in Good Standing'):
        state = State(
            '202101',
            'kmarx@marxists.org',
            raw=json.dumps({
                'Email': 'kmarx@marxists.org',
                'first_name': 'Karl',
                'last_name': 'Marx',
                'membership_status': membership_status
            }),
            status=State.UNPROCESSED
        )
        state.save()
        return state

    def create_friedrich_state(self):
        state = State(
            '202101',
            'fengels@marxists.org',
            raw=json.dumps({
                'Email': 'fengles@marxists.org',
                'first_name': 'Friedrich',
                'last_name': 'Engels',
                'membership_status': 'Member in Good Standing'
            }),
            status=State.UNPROCESSED
        )
        state.save()
        return state

    def get_karl_person(self):
        return Person(
            given_name='Karl',
            family_name='Marx',
            email_addresses = ['kmarx@marxists.org'])

    def get_friedrich_person(self):
            return Person(
                given_name='Friedrich',
                family_name='Engels',
                email_addresses = ['fengles@marxists.org'])
