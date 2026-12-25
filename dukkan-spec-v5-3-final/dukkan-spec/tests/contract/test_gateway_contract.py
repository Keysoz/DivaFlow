"""The gateway models on both nodes must stay in step (TASK-PUB-02).

The cloud never imports local-api, so the two pydantic models are separate. This
contract test fails as soon as one side adds or renames a field.
"""

from cloud_api.schemas import GatewayChangesPage as CloudChanges
from cloud_api.schemas import GatewayItem as CloudItem
from local_api.models import GatewayChanges as LocalChanges
from local_api.models import GatewayItem as LocalItem


def test_gateway_item_fields_match() -> None:
    assert set(CloudItem.model_fields) == set(LocalItem.model_fields)


def test_gateway_changes_fields_match() -> None:
    assert set(CloudChanges.model_fields) == set(LocalChanges.model_fields)
