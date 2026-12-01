import asyncio
import ipaddress

import pytest

from app.dot_rtc_v1 import DesktopRTC, allowed_offer, rtc_networks


def offer(*candidates):
    return "\r\n".join(["v=0","o=- 1 1 IN IP4 0.0.0.0","s=-","t=0 0",
        "m=video 9 UDP/TLS/RTP/SAVPF 96","c=IN IP4 0.0.0.0","a=recvonly","a=rtcp-mux",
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
        "a=candidate:7 1 UDP 100 192.168.50.255 50000 typ host",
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
                  base.replace("a=rtcp-mux",""),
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


def test_task_stop_closes_all_matching_desktop_rtc_peers():
    async def scenario():
        manager=DesktopRTC()
        finished=[]
        class Peer:
            async def close(self):
                finished.append("closed")
        async def finish(frame,error):
            finished.append((frame,error))
        manager.peers["one"]={"owner":"a","task_id":"task","pc":Peer(),
            "finish":finish,"last_frame":"frame-one"}
        manager.peers["two"]={"owner":"a","task_id":"task","pc":Peer(),
            "finish":finish,"last_frame":"frame-two"}
        manager.peers["other"]={"owner":"b","task_id":"task","pc":Peer(),
            "finish":finish,"last_frame":"other"}
        assert await manager.stop_task("a","task",error="Desktop task stopped")==2
        assert set(manager.peers)=={"other"}
        assert finished.count(("frame-one","Desktop task stopped"))==1
        assert finished.count(("frame-two","Desktop task stopped"))==1
        assert finished.count("closed")==2
    asyncio.run(scenario())


def test_real_receive_only_rtc_decodes_video_and_releases_peer(monkeypatch):
    """Two in-process peers, no STUN/TURN or external network required."""
    import base64
    import io
    from aiortc import RTCPeerConnection, RTCConfiguration, RTCSessionDescription
    from PIL import Image

    async def scenario():
        client=RTCPeerConnection(RTCConfiguration(iceServers=[]))
        manager=DesktopRTC()
        tracks=asyncio.Queue()
        calls=[]
        with Image.new("RGB",(800,450),"blue") as source:
            out=io.BytesIO()
            source.save(out,format="JPEG")
        encoded=base64.b64encode(out.getvalue()).decode()
        async def capture():
            calls.append("capture")
            return encoded
        async def finish(frame,error):
            calls.append(("finish",frame==encoded,error))
        @client.on("track")
        def received(track):
            tracks.put_nowait(track)
        try:
            client.addTransceiver("video",direction="recvonly")
            await asyncio.wait_for(client.setLocalDescription(await client.createOffer()),timeout=10)
            addresses=set()
            for line in client.localDescription.sdp.splitlines():
                if line.startswith("a=candidate:"):
                    ip=ipaddress.ip_address(line.split()[4])
                    if not (ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified or ip.is_reserved):
                        addresses.add(str(ip)+("/32" if ip.version==4 else "/128"))
            if not addresses:
                pytest.skip("Host has no eligible non-loopback ICE interface")
            monkeypatch.setenv("CHAT2API_DOT_RTC_ENABLED","1")
            monkeypatch.setenv("CHAT2API_DOT_RTC_CLIENT_CIDRS",",".join(sorted(addresses)))
            answer=await manager.open("owner","task",client.localDescription.sdp,capture,finish,encoded)
            await client.setRemoteDescription(RTCSessionDescription(sdp=answer["sdp"],type=answer["type"]))
            track=await asyncio.wait_for(tracks.get(),timeout=10)
            frame=await asyncio.wait_for(track.recv(),timeout=15)
            second=await asyncio.wait_for(track.recv(),timeout=10)
            assert frame.width==800 and frame.height==450 and second.pts>frame.pts
            assert "capture" in calls
            assert not await manager.stop(answer["peer_id"],owner="other",task_id="task")
            assert await manager.stop(answer["peer_id"],owner="owner",task_id="task")
            assert [x for x in calls if isinstance(x,tuple)]==[("finish",True,"")]
        finally:
            await manager.close()
            await client.close()
    asyncio.run(scenario())


def test_operator_turn_configuration_is_fail_closed_and_credentials_are_per_peer(monkeypatch):
    import base64
    import hashlib
    import hmac
    from app.dot_rtc_v1 import turn_config, turn_credential, rtc_stun_url, rtc_enabled
    monkeypatch.setenv("CHAT2API_DOT_RTC_ENABLED","1")
    monkeypatch.setenv("CHAT2API_DOT_RTC_CLIENT_CIDRS","8.8.4.4/32")
    monkeypatch.setenv("CHAT2API_DOT_RTC_TURN_ENABLED","1")
    monkeypatch.setenv("CHAT2API_DOT_RTC_TURN_IP","8.8.8.8")
    monkeypatch.setenv("CHAT2API_DOT_RTC_TURN_SECRET","s"*32)
    monkeypatch.setenv("CHAT2API_DOT_RTC_TURN_RELAY_CIDRS","8.8.8.0/24")
    config=turn_config()
    assert config[0]=="turn:8.8.8.8:3478?transport=udp"
    assert rtc_stun_url()=="stun:8.8.8.8:3478"
    user,password=turn_credential(config,"a"*32,now=1000)
    assert user=="2860:dot-"+"a"*32
    assert password==base64.b64encode(hmac.new(b"s"*32,user.encode(),hashlib.sha1).digest()).decode()
    assert turn_credential(config,"b"*32,now=1000)!=(user,password)
    for bad in ("127.0.0.1","10.0.0.1","169.254.169.254","example.org","8.8.8.8:3478"):
        monkeypatch.setenv("CHAT2API_DOT_RTC_TURN_IP",bad)
        assert turn_config() is None and not rtc_enabled() and not rtc_stun_url()


def test_turn_public_offer_and_relay_only_answer():
    from app.dot_rtc_v1 import relay_answer
    direct=(ipaddress.ip_network("192.168.50.0/24"),ipaddress.ip_network("8.8.4.4/32"))
    value=offer("a=candidate:1 1 UDP 100 192.168.50.12 50000 typ host",
                "a=candidate:2 1 UDP 100 8.8.4.4 50001 typ srflx")
    sanitized=allowed_offer(value,direct,public_only=True)
    assert "192.168.50.12" not in sanitized and "8.8.4.4" in sanitized
    networks=(ipaddress.ip_network("8.8.8.0/24"),)
    answer=offer("a=candidate:1 1 UDP 100 192.168.50.12 50000 typ host",
                 "a=candidate:2 1 UDP 100 8.8.8.9 50001 typ relay raddr 192.168.50.12 rport 50000",
                 "a=candidate:3 1 UDP 100 8.8.4.4 50002 typ relay").replace("a=recvonly","a=sendonly")
    sanitized=relay_answer(answer,networks)
    assert sanitized.count("a=candidate:")==1 and "8.8.8.9 50001 typ relay" in sanitized
    assert "192.168.50.12" not in sanitized and "8.8.4.4" not in sanitized and "raddr" not in sanitized
    assert "m=video 50001 " in sanitized and "c=IN IP4 8.8.8.9" in sanitized
    with pytest.raises(ValueError):
        relay_answer(offer("a=candidate:1 1 UDP 100 192.168.50.12 50000 typ host"),networks)


def test_browser_turn_offer_rejects_direct_and_unapproved_relay():
    networks=(ipaddress.ip_network("8.8.4.4/32"),)
    relay=(ipaddress.ip_network("8.8.8.0/24"),)
    value=offer("a=candidate:1 1 UDP 100 8.8.4.4 50000 typ host",
                "a=candidate:2 1 UDP 100 8.8.8.9 50001 typ relay raddr 10.1.1.2 rport 60000",
                "a=candidate:3 1 UDP 100 9.9.9.9 50002 typ relay",
                "a=candidate:4 1 UDP 100 10.1.1.2 50003 typ relay")
    assert "8.8.8.9" not in allowed_offer(value,networks,public_only=True)
    sanitized=allowed_offer(value,networks,public_only=True,relay_networks=relay)
    assert sanitized.count("a=candidate:")==1
    assert "8.8.8.9 50001 typ relay" in sanitized
    assert "8.8.4.4" not in sanitized and "9.9.9.9" not in sanitized and "10.1.1.2" not in sanitized
    with pytest.raises(ValueError):
        allowed_offer(offer("a=candidate:1 1 UDP 100 8.8.4.4 50000 typ host"),networks,relay_networks=relay)


def test_desktop_rtc_frame_interval_targets_thirty_fps():
    from app.dot_rtc_v1 import DESKTOP_FRAME_INTERVAL_SECONDS
    assert DESKTOP_FRAME_INTERVAL_SECONDS<=1/30



def test_peer_disconnect_grace_expires_and_recovers_without_leaking_capture():
    from app.dot_rtc_v1 import (
        DISCONNECTED_GRACE_SECONDS, note_peer_connection_state, peer_disconnect_expired,
    )
    row={"disconnected_at":None}
    note_peer_connection_state(row,"disconnected",now=10)
    assert row["disconnected_at"]==10
    assert not peer_disconnect_expired(row,now=10+DISCONNECTED_GRACE_SECONDS-0.01)
    assert peer_disconnect_expired(row,now=10+DISCONNECTED_GRACE_SECONDS)
    # A recovered ICE connection clears the old timer; a later disconnect
    # starts a fresh bounded grace window instead of inheriting stale time.
    note_peer_connection_state(row,"connected",now=20)
    assert row["disconnected_at"] is None
    assert not peer_disconnect_expired(row,now=100)
    note_peer_connection_state(row,"disconnected",now=100)
    assert not peer_disconnect_expired(row,now=104.99)
    assert peer_disconnect_expired(row,now=105)
