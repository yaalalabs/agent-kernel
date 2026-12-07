"""Create an OpenFGA store holding Open Agent Kernel's packaged model and this example's grants.

Run it once the container answers (`docker compose up -d`), then export what it prints and start app.py.
The test calls `seed()` the same way.
"""

import json

from agentkernel.identity import OpenFGAAuthorizer
from openfga_sdk import ClientConfiguration, CreateStoreRequest
from openfga_sdk.client.models import ClientTuple
from openfga_sdk.sync import OpenFgaClient

API_URL = "http://localhost:8089"

# The grants, as tuples of the packaged model: (user, relation, object). Names are written as the
# authorizer asks about them, which `OpenFGAAuthorizer.encode` gives (none of these needs escaping, but a
# group named `eng:platform` would be `group:eng%3Aplatform`). The callers' groups are not written: they
# travel with each question, taken from the request.
GRANTS = [
    (
        OpenFGAAuthorizer.encode("group:support") + "#member",
        "write",
        OpenFGAAuthorizer.encode("agent:triage"),
    ),
    (
        OpenFGAAuthorizer.encode("group:finance") + "#member",
        "read",
        OpenFGAAuthorizer.encode("agent:triage"),
    ),
    (
        OpenFGAAuthorizer.encode("user:alice"),
        "read",
        OpenFGAAuthorizer.encode("agent:billing"),
    ),
]


def seed(api_url: str = API_URL) -> dict[str, str]:
    """Create the store, write the model and the grants, and return the settings app.py reads."""
    client = OpenFgaClient(ClientConfiguration(api_url=api_url))
    try:
        store_id = client.create_store(
            CreateStoreRequest(name="oak-authorization-example")
        ).id
        client.set_store_id(store_id)
        model = json.loads(
            OpenFGAAuthorizer.PACKAGED_MODEL.with_suffix(".json").read_text()
        )
        model_id = client.write_authorization_model(model).authorization_model_id
        client.write_tuples(
            [
                ClientTuple(user=user, relation=relation, object=object_)
                for user, relation, object_ in GRANTS
            ]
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
