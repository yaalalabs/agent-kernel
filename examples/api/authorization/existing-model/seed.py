"""Create an OpenFGA store holding Acme's own model (model.fga) and Acme's grants on the billing agent.

This stands in for the store an enterprise already runs: nothing here is written in Open Agent Kernel's names.
Run it once the container answers (`docker compose up -d`), then export what it prints and start app.py. The
test calls `seed()` the same way.
"""

import json
from pathlib import Path

from openfga_sdk import ClientConfiguration, CreateStoreRequest
from openfga_sdk.client.models import ClientTuple
from openfga_sdk.sync import OpenFgaClient

API_URL = "http://localhost:8089"
MODEL = Path(__file__).with_name("model.json")

# Acme's grants, as tuples of its model: (user, relation, object). Both job roles operate the agent and may view
# invoices; only FIN_APPROVER may refund. Who holds which job role is not written: OAK sends the caller's roles
# with each question, taken from the request.
GRANTS = [
    ("job_role:FIN_APPROVER#member", "operator", "ai_agent:billing"),
    ("job_role:SUPPORT#member", "operator", "ai_agent:billing"),
    ("job_role:FIN_APPROVER#member", "can_view_invoices", "ai_agent:billing"),
    ("job_role:SUPPORT#member", "can_view_invoices", "ai_agent:billing"),
    ("job_role:FIN_APPROVER#member", "can_refund", "ai_agent:billing"),
]


def seed(api_url: str = API_URL) -> dict[str, str]:
    """Create the store, write the model and the grants, and return the settings app.py reads."""
    client = OpenFgaClient(ClientConfiguration(api_url=api_url))
    try:
        store_id = client.create_store(CreateStoreRequest(name="acme-existing-model")).id
        client.set_store_id(store_id)
        model_id = client.write_authorization_model(json.loads(MODEL.read_text())).authorization_model_id
        client.write_tuples(
            [ClientTuple(user=user, relation=relation, object=object_) for user, relation, object_ in GRANTS]
        )
    finally:
        client.close()
    return {
        "AK_AUTHORIZATION__OPENFGA__STORE_ID": store_id,
        "AK_AUTHORIZATION__OPENFGA__AUTHORIZATION_MODEL_ID": model_id,
    }


if __name__ == "__main__":
    for name, value in seed().items():
        print(f"export {name}={value}")
