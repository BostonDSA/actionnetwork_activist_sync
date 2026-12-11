"""
This lambda watches item updates on a DynamoDB changes. It only
cares about new items. Those items have the raw data that represents
a single rows of an ActionKit export CSV. These rows get synced
into ActionNetwork via API.
"""

import json
import os

from agate.rows import Row
from keycloak import KeycloakAdmin
from tenacity import Retrying, stop_after_attempt, wait_fixed

from actionnetwork_activist_sync.actionnetwork import ActionNetwork
from actionnetwork_activist_sync.field_mapper import FieldMapper
from actionnetwork_activist_sync.keycloak import KeycloakService
from actionnetwork_activist_sync.logging import get_logger
from actionnetwork_activist_sync.state_model import State
from actionnetwork_activist_sync.util import get_secret

BATCH_SIZE = 200
RETRY_DELAY = 5
MAX_FAILURES_IN_A_ROW = 5

def lambda_handler(event, context):
    """
    This handler gets triggered by the step function after the ingester has converted
    CSV rows into DynamoDB items. It handles creating new and updating existing users.
    """

    logger = get_logger('lambda_processor')

    def log_retry(retry_state):
        logger.warning('Retrying after error', extra={
            'attempt': retry_state.attempt_number,
            'exception': str(retry_state.outcome.exception())
        })

    dry_run = os.environ.get('DRY_RUN') != '0'
    deactivate_non_members = os.environ.get('KEYCLOAK_DEACTIVATE_NON_MEMBERS') == '1'

    api_key = get_secret('ACTIONNETWORK_API_KEY')

    actionnetwork = get_actionnetwork(api_key)
    keycloak = get_keycloak()

    logger.info(
        'Starting to process DynamoDB items', extra={
            'dry_run': dry_run
        })

    new = event['new_members'] if 'new_members' in event else 0
    updated = event['updated_members'] if 'updated_members' in event else 0
    failed = event['failed_members'] if 'failed_members' in event else 0

    unprocessed = State.query(
        hash_key=event['batch'],
        filter_condition=State.status == State.UNPROCESSED,
        limit=BATCH_SIZE
    )

    failed_in_a_row = []

    for item in unprocessed:

        item.status = State.PROCESSING
        item.save()

        try:
            from_csv = json.loads(item.raw)
            row = Row(from_csv.values(), from_csv.keys())
            field_mapper = FieldMapper(row)
            people = actionnetwork.get_people_by_email(item.email)

            if len(people) == 0:
                person = field_mapper.get_actionnetwork_person()

                logger.info('Creating new member', extra={'email': item.email})
                new += 1

                if not dry_run:
                    for attempt in Retrying(stop=stop_after_attempt(3), wait=wait_fixed(RETRY_DELAY), before_sleep=log_retry):
                        with attempt:
                            try:
                                actionnetwork.create_person(**person)
                            except json.JSONDecodeError as e:
                                logger.warning('ActionNetwork returned non-JSON response', extra={
                                    'email': item.email,
                                    'response_text': e.doc,
                                })
                                raise
            else:
                for existing_person in people:
                    field_mapper.person_id = existing_person.get_actionnetwork_id()
                    updated_person = field_mapper.get_actionnetwork_person()
                    field_mapper.overrides = existing_person.get_overrides()

                    logger.info('Updating member', extra={
                        'person_id': field_mapper.person_id,
                        'email': item.email
                        })
                    updated += 1

                    if not dry_run:
                        for attempt in Retrying(stop=stop_after_attempt(3), wait=wait_fixed(RETRY_DELAY), before_sleep=log_retry):
                            with attempt:
                                try:
                                    actionnetwork.update_person(**updated_person)
                                except json.JSONDecodeError as e:
                                    logger.warning('ActionNetwork returned non-JSON response', extra={
                                        'email': item.email,
                                        'response_text': e.doc,
                                    })
                                    raise

            #region keycloak
            keycloak_user = keycloak.get_user_by_email(item.email)

            is_active_member = field_mapper.get_is_active_member()

            if keycloak_user:
                logger.info('Updating keycloak', extra={
                    'keycloak_user_id': keycloak_user
                })

                enabled = True
                if not is_active_member:
                    enabled = keycloak_user.get('enabled', True)
                    if enabled and not keycloak.is_kept_active(keycloak_user['id']):
                        logger.info(
                            'Deactivating keycloak user' if deactivate_non_members else 'Would deactivate keycloak user',
                            extra={
                                'keycloak_user_id': keycloak_user['id'],
                                'expiry_year': field_mapper.get_expiry_year()
                            })
                        if deactivate_non_members:
                            enabled = False

                for attempt in Retrying(stop=stop_after_attempt(3), wait=wait_fixed(RETRY_DELAY), before_sleep=log_retry):
                    with attempt:
                        keycloak.update_user(field_mapper, keycloak_user, enabled)

            elif is_active_member:
                logger.info('Creating new user in keycloak', extra={
                    'email': item.email
                })

                for attempt in Retrying(stop=stop_after_attempt(3), wait=wait_fixed(RETRY_DELAY), before_sleep=log_retry):
                    with attempt:
                        keycloak.create_user(field_mapper)

            else:
                logger.info('Not creating keycloak user for non-member', extra={
                    'email': item.email,
                    'expiry_year': field_mapper.get_expiry_year()
                })
            #endregion keycloak

            item.status = State.PROCESSED
            item.save()
            failed_in_a_row = []
        except Exception as e:
            logger.error('Failed to process member, skipping', extra={
                'email': item.email,
                'exception': str(e)
            })
            failed += 1
            item.status = State.FAILED
            item.save()
            failed_in_a_row.append(item)

            if len(failed_in_a_row) >= MAX_FAILURES_IN_A_ROW:
                logger.error('Too many failures in a row, stopping', extra={
                    'failed_in_a_row': len(failed_in_a_row)
                })
                for failed_item in failed_in_a_row:
                    failed_item.status = State.UNPROCESSED
                    failed_item.save()
                raise RuntimeError('Too many failures in a row') from e

    logger.info('Finished processing batch of records', extra={
        'new': new,
        'update': updated,
        'failed': failed
    })

    remainder = State.count(
        hash_key=event['batch'],
        filter_condition=State.status == State.UNPROCESSED
        )

    result = {
        'new_members': new,
        'updated_members': updated,
        'failed_members': failed,
        'hasMore': (remainder != 0)
    }

    event.update(result)
    return event

def get_actionnetwork(api_k):
    """Creates an ActionNetwork object.

    This function is a helper for mocking in tests"""

    return ActionNetwork(api_k)

def get_keycloak():
    """
    Gets a KeycloakAdmin object to interact with the Keycloak API
    """

    return KeycloakService(
        KeycloakAdmin(
            server_url="https://auth.bostondsa.org/",
            client_id=os.environ.get('KEYCLOAK_CLIENT_ID'),
            client_secret_key=os.environ.get('KEYCLOAK_CLIENT_SECRET_KEY'),
            realm_name=os.environ.get('KEYCLOAK_REALM'),
            verify=True
        )
    )
