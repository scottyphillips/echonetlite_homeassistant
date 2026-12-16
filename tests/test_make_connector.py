"""Proposal 001 §3.2: make_connector must work end to end through the real
connector — not just the Wire and pychonet in isolation (Claude review,
2026-12-16). Every connector test here drives ECHONETConnector.startup()
and poll_pychonet(); before the factory fix they fail with
KeyError: 'echonetlite' (no api in hass.data) or against wrongly seeded
instance state."""

import pytest

from helpers import DeviceProfile


class HumanDetectionProfile(DeviceProfile):
    """Minimal non-Sharp profile: human detection sensor (0x00/0x07).

    Proves the Wire is device-selectable and that the connector factory does
    not secretly assume the Sharp air cleaner.
    """

    def init_device(self, wire):
        wire.status = 0x41  # HUMAN_DETECTION_MAP: detected

    def get_values(self, wire):
        return {0x80: b"\x30", 0xB1: bytes([wire.status])}

    def apply_set(self, wire, payload):
        raise AssertionError("human detection profile is read-only")


@pytest.mark.asyncio
async def test_make_connector_sharp_default_starts_and_polls(make_connector):
    c = make_connector()
    await c.startup()
    data = await c.poll_pychonet(batches_override=[[0x80, 0xA0]])
    assert data


@pytest.mark.parametrize("wire", [HumanDetectionProfile()], indirect=True)
@pytest.mark.asyncio
async def test_make_connector_non_sharp_profile_starts_and_polls(make_connector, wire):
    c = make_connector(
        eojgc=0x00,
        eojcc=0x07,
        manufacturer="Generic",
        ntfmap=[],
        getmap=[0x80, 0xB1],
        setmap=[0x80],
    )
    await c.startup()
    data = await c.poll_pychonet(batches_override=[[0x80, 0xB1]])
    assert {0x80, 0xB1} <= set(data)


@pytest.mark.asyncio
async def test_make_connector_eojci_override_is_the_seeded_instance(make_connector):
    c = make_connector(eojci=2)
    assert c._eojci == 2
    await c.startup()
    data = await c.poll_pychonet(batches_override=[[0x80, 0xA0]])
    assert data


def test_make_connector_rejects_unknown_kwargs(make_connector):
    """A typo'd or misplaced kwarg (the old silent profile= trap) must fail
    loudly at the factory, not disappear into the instance-data dict."""
    with pytest.raises(TypeError, match="profile"):
        make_connector(profile=HumanDetectionProfile())


@pytest.mark.asyncio
async def test_poll_pychonet_serves_the_rest_when_one_batch_is_nakd(
    wire, make_connector
):
    """003 T1 shape, through the real connector: a NAKed batch is skipped,
    the other batches still return data, no raise.

    The NAKed batch must contain only data EPCs: pychonet's receiver never
    counts failures for the map EPCs (0x9E/0x9F/0x9D) or the identity EPCs
    (0x83/0x8A/0x8C), so a NAK mixing those with data EPCs lands under the
    OPC count and is treated as a *success* serving cached values
    (verified empirically: a NAK on [0x8C, 0xF1] — 0x8C is the product
    code, never counted — leaves failure=1 of 2).
    0xF2/0xF3 are class data EPCs, so both count and the batch fails."""
    c = make_connector()
    await c.startup()
    wire.nak_batches = [[0xF2, 0xF3]]
    data = await c.poll_pychonet(batches_override=[[0x80, 0xA0], [0xF2, 0xF3]])
    assert {0x80, 0xA0} <= set(data)
    assert not {0xF2, 0xF3} & set(data)


@pytest.mark.asyncio
async def test_poll_pychonet_times_out_dropped_batch_quickly(
    fake_api, wire, make_connector
):
    """003 T4 shape, through the real connector: a dropped batch waits the
    lowered message_timeout, is skipped, and the other batches still return."""
    c = make_connector()
    await c.startup()
    fake_api.configure(message_timeout=3)
    wire.drop_batches = [[0xF2, 0xF3]]
    data = await c.poll_pychonet(batches_override=[[0x80, 0xA0], [0xF2, 0xF3]])
    assert {0x80, 0xA0} <= set(data)
