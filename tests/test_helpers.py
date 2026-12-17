"""Proposal 001 §5: the extracted Wire must demonstrably support the 003
scenarios — per-request batch NAKs and dropped requests that produce a
genuine pychonet timeout. Both hooks default to empty lists, so these tests
also pin that default behaviour is untouched."""

import asyncio
import time

import pytest
from pychonet import ECHONETAPIClient
from pychonet.lib.const import GET, GET_SNA, GETRES
from pychonet.lib.functions import buildEchonetMsg

from helpers import Wire

HOST = "helpers-test.invalid"


def _get_frame(epcs, tid=1):
    return buildEchonetMsg(
        {
            "TID": tid,
            "DEOJGC": 1,
            "DEOJCC": 0x35,
            "DEOJCI": 1,
            "ESV": GET,
            "OPC": [{"EPC": epc, "PDC": 1, "EDT": 0x20} for epc in epcs],
        }
    )


@pytest.mark.asyncio
async def test_nak_batches_reject_only_the_matching_request():
    """003 T1 shape: a batch that intersects nak_batches is rejected as a
    whole frame (GET_SNA); a request that does not intersect gets GETRES."""
    wire = Wire()
    replies = []

    async def collect(data, addr):  # Wire.send schedules this via create_task
        replies.append(data)

    wire.subscribe(collect)
    wire.nak_batches = [[0xA0]]
    wire.send(_get_frame([0x80, 0xA0]), (HOST, 161))
    wire.send(_get_frame([0x80], tid=2), (HOST, 161))
    await asyncio.sleep(0)  # let the reply tasks run
    assert replies[0][10] == GET_SNA
    assert replies[1][10] == GETRES


@pytest.mark.asyncio
async def test_dropped_request_times_out_with_a_short_message_timeout():
    """003 T4 shape: a dropped batch gets no reply, so pychonet's reply-wait
    loop times out — quickly, because message_timeout was lowered. At the
    default (MESSAGE_TIMEOUT = 200 ticks of 0.1 s) this would burn ~20 s."""
    wire = Wire()
    api = ECHONETAPIClient(wire)
    api._logger = lambda *args: None
    api.configure(message_timeout=3)
    api._state[HOST] = {"available": True, "instances": {}}
    wire.drop_batches = [[0x80]]
    started = time.monotonic()
    result = await api.echonetMessage(
        HOST, 1, 0x35, 1, GET, [{"EPC": 0x80, "PDC": 1, "EDT": 0x20}]
    )
    elapsed = time.monotonic() - started
    assert result is False
    assert elapsed < 5  # 0.3 s tick budget + overhead, not the ~20 s default
    assert len(wire.frames) == 1  # the request went out; it simply went unanswered
