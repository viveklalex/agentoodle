from fastapi import Depends

from agentoodle.security import require_api_key


# Route modules use both dependencies so API-key protection can be enabled with one setting.
protected = [Depends(require_api_key)]
