"""The Overseer: an always-on supervision layer above Agentoodle's agent fleet.

Three systems that check each other (docs/overseer-plan.md):
  * Brain      (overseer.brain)     observes, thinks and PROPOSES actions; it never executes anything itself.
  * Guardian   (overseer.guardian)  deterministic policy + risk engine; signs verdicts; owns the kill switch.
  * Gateway    (overseer.gateway)   executes only actions that carry a valid, unexpired Guardian signature.

Plus the awareness sensors (overseer.sensors), the Owner Intelligence vault (overseer.vault) and the
Control Center / Live Intelligence API (agentoodle.api.routes.overseer).
"""
