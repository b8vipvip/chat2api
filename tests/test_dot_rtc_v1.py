import asyncio
import ipaddress

import pytest

from app.dot_rtc_v1 import DesktopRTC, allowed_offer, rtc_networks


def offer(*candidates):
    return "\r\n".join(["v=0","o=- 1 1 IN IP4 0.0.0.0","s=-","t=0 0",
        "m=video 9 UDP/TLS/RTP/SAVPF 96","c=IN IP4 0.0.0.0","a=recvonly",
        "a=ice-ufrag:test","a=ice-pwd:long-password-for-ice",*candidates,"a=end-of-candidates",""])


def test_ice_offer_filters_unsafe_and_unapproved_addresses(monkeypatch):
    monkeypatch.setenv("CHAT2API_DOT_RTC_ENABLED","1")
    monkeypatch.setenv("CHAT2API_DOT_RTC_CLIENT_CIDRS","192.168.50.0/24")
    networks=rtc_networks()
    assert networks==(ipaddress.ip_network("192.168.50.0/24"),)
    result=allowed_offer(offer(
        "a=candidate:1 1 UDP 100 192.168.50.12 50000 typ host",
        "a=candidate:2 1 UDP 100 127.0.0.1 50000 typ host",
        "a=candidate:3 1 UDP 100 169.254.169.254 50000 typ host",
        "a=candidate:4 1 UDP 100 192.168.51.12 50000 typ host",
        "a=candidate:5 1 UDP 100 desktop.local 50000 typ host",
        "a=candidate:6 1 UDP 100 192.168.50.13 50000 typ relay",
    ),networks)
    assert "192.168.50.12" in result and result.count("a=candidate:")==1
    assert all(x not in result for x in ("127.0.0.1","169.254","192.168.51.12","desktop.local","typ relay"))
    with pytest.raises(ValueError):
        allowed_offer(offer("a=candidate:1 1 UDP 100 192.168.51.12 50000 typ host"),networks)
    monkeypatch.setenv("CHAT2API_DOT_RTC_CLIENT_CIDRS","0.0.0.0/0")
    assert not rtc_networks()


def test_reject_audio_data_channels_sendonly_and_candidate_budget():
    networks=(ipaddress.ip_network("192.168.50.0/24"),)
    base=offer("a=candidate:1 1 UDP 100 192.168.50.12 50000 typ host")
    for value in (base+"m=audio 9 UDP/TLS/RTP/SAVPF 96\r\n",
                  base+"m=application 9 UDP/DTLS/SCTP webrtc-datachannel\r\n",
                  base.replace("a=recvonly","a=sendonly"),
                  offer(*(f"a=candidate:{i} 1 UDP 100 192.168.50.12 {50000+i} typ host" for i in range(9)))):
        with pytest.raises(ValueError):
            allowed_offer(value,networks)


def test_peer_close_owner_task_scope_and_exactly_once_finish():
    async def scenario():
        manager=DesktopRTC()
        calls=[]
        async def finish(frame,error):
            calls.append((frame,error))
        class Peer:
            async def close(self):
                calls.append("closed")
        manager.peers["peer"]={"owner":"a","task_id":"task","pc":Peer(),
            "finish":finish,"last_frame":"latest"}
        assert not await manager.stop("peer",owner="b",task_id="task")
        assert not await manager.stop("peer",owner="a",task_id="another")
        assert await manager.stop("peer",owner="a",task_id="task")
        assert not await manager.stop("peer",owner="a",task_id="task")
        assert calls==["closed",("latest","")]
    asyncio.run(scenario())
