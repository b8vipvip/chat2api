"""Opt-in, receive-only Dot desktop WebRTC. No unrestricted ICE egress."""
from __future__ import annotations

import asyncio
import base64
import importlib.util
import io
import ipaddress
import os
import re
import time
import uuid
from fractions import Fraction

MAX_SDP = 32768
MAX_PEERS = 2
MAX_CANDIDATES = 8
MAX_DURATION = 300


def rtc_networks():
    raw=os.environ.get("CHAT2API_DOT_RTC_CLIENT_CIDRS","")
    if os.environ.get("CHAT2API_DOT_RTC_ENABLED")!="1" or not raw or len(raw)>1024:
        return ()
    try:
        networks=tuple(ipaddress.ip_network(item.strip(),strict=True) for item in raw.split(","))
        if not networks or len(networks)>16 or any(n.prefixlen < (24 if n.version==4 else 64) for n in networks):
            return ()
        return networks
    except ValueError:
        return ()


def rtc_enabled():
    return bool(rtc_networks()) and importlib.util.find_spec("aiortc") is not None


def allowed_offer(sdp, networks):
    """Only one receive-only video section and bounded literal UDP candidates.
    
    Reject relay, multicast, loopback, link-local, mDNS and non-approved IPs.
    No trickle endpoint, arbitrary ICE server URLs, audio or SCTP data channels.
    """
    if not isinstance(sdp,str) or len(sdp)>MAX_SDP or "\x00" in sdp or not networks:
        raise ValueError("Invalid WebRTC offer")
    lines=sdp.replace("\r\n","\n").split("\n")
    if any("\r" in line or len(line)>2048 for line in lines):
        raise ValueError("Invalid SDP line")
    media=[line for line in lines if line.startswith("m=")]
    if len(media)!=1 or not re.fullmatch(r"m=video [1-9][0-9]{0,4} UDP/TLS/RTP/SAVPF(?: [0-9]{1,3}){1,24}",media[0]):
        raise ValueError("Only a single video receiver is allowed")
    video=lines[lines.index(media[0])+1:]
    if video.count("a=recvonly")!=1 or lines.count("a=recvonly")!=1 or any(line in {"a=sendrecv","a=sendonly","a=inactive"} for line in lines):
        raise ValueError("Only receive-only video is allowed")
    if video.count("a=rtcp-mux")!=1:
        raise ValueError("RTCP multiplexing is required")
    accepted=[]
    output=[]
    count=0
    for line in lines:
        if line.startswith("a=candidate:"):
            count+=1
            if count>32:
                raise ValueError("Too many ICE candidates")
            parts=line.split()
            if len(parts)<8 or parts[1]!="1" or parts[2].lower()!="udp" or parts[6]!="typ" or parts[7] not in {"host","srflx"}:
                continue
            try:
                ip=ipaddress.ip_address(parts[4])
                port=int(parts[5])
            except ValueError:
                continue
            if (ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified or ip.is_reserved
                    or getattr(ip,"ipv4_mapped",None) is not None or "%" in parts[4]
                    or not 1024<=port<=65535 or not any(
                        ip in net and (net.version==6 or net.prefixlen>=31 or ip not in {net.network_address,net.broadcast_address})
                        for net in networks)):
                continue
            if (ip,port) in accepted:
                continue
            if len(accepted)>=MAX_CANDIDATES:
                raise ValueError("Too many authorized ICE candidates")
            accepted.append((ip,port))
            # Reconstruct only known candidate fields. In particular, discard
            # related address and arbitrary extensions from the supplied SDP.
            output.append("a=candidate:"+str(len(accepted))+" 1 UDP 2130706431 "+str(ip)+" "+str(port)+" typ host")
        elif line.startswith(("a=remote-candidates:","a=ice-options:","a=ice-lite","a=end-of-candidates")):
            continue
        elif line:
            output.append(line)
    if not accepted:
        raise ValueError("No authorized literal UDP ICE candidate")
    output.append("a=end-of-candidates")
    return "\r\n".join(output)+"\r\n"


class DesktopRTC:
    def __init__(self):
        self.peers={}

    async def stop(self, peer_id, *, owner=None, task_id=None, error=""):
        row=self.peers.get(peer_id)
        if row is None or (owner is not None and (row["owner"]!=owner or row["task_id"]!=task_id)):
            return False
        self.peers.pop(peer_id,None)
        timer=row.get("watchdog")
        if timer and timer is not asyncio.current_task():
            timer.cancel()
        track=row.get("track")
        if track:
            track.stop()
        try:
            if row.get("pc"):
                await asyncio.wait_for(row["pc"].close(),timeout=5)
        finally:
            await row["finish"](row["last_frame"],error or row.get("capture_error",""))
        return True

    async def close(self):
        await asyncio.gather(*(self.stop(peer_id) for peer_id in list(self.peers)),return_exceptions=True)

    async def open(self, owner, task_id, sdp, capture, finish, initial_frame):
        if not rtc_enabled():
            raise ValueError("Desktop WebRTC is disabled")
        if len(self.peers)>=MAX_PEERS or any(row["owner"]==owner for row in self.peers.values()):
            raise ValueError("Desktop WebRTC capacity reached")
        networks=rtc_networks()
        sdp=allowed_offer(sdp,networks)
        from aiortc import RTCPeerConnection, RTCConfiguration, RTCSessionDescription, VideoStreamTrack
        from aiortc.mediastreams import MediaStreamError
        from av import VideoFrame
        from PIL import Image
        manager=self
        peer_id=uuid.uuid4().hex
        row={"owner":owner,"task_id":task_id,"finish":finish,"last_frame":initial_frame,
             "capture_error":"","created":time.monotonic()}
        self.peers[peer_id]=row

        class DesktopTrack(VideoStreamTrack):
            def __init__(self):
                super().__init__()
                self.started=None
                self.last_at=0.0

            async def recv(self):
                if self.readyState!="live" or peer_id not in manager.peers:
                    raise MediaStreamError
                try:
                    await asyncio.sleep(max(0.0,0.05-(time.monotonic()-self.last_at)))
                    self.last_at=time.monotonic()
                    if rtc_networks()!=networks:
                        raise RuntimeError("WebRTC network authorization changed")
                    encoded=await capture()
                    if peer_id not in manager.peers:
                        raise MediaStreamError
                    raw=base64.b64decode(encoded,validate=True)
                    if len(raw)>30000:
                        raise ValueError("Frame budget")
                    with Image.open(io.BytesIO(raw)) as source:
                        if source.format!="JPEG" or source.size!=(800,450):
                            raise ValueError("Unexpected desktop frame")
                        with source.convert("RGB") as image:
                            frame=VideoFrame.from_image(image)
                    row["last_frame"]=encoded
                    now=time.monotonic()
                    if self.started is None:
                        self.started=now
                    frame.pts=int((now-self.started)*90000)
                    frame.time_base=Fraction(1,90000)
                    return frame
                except asyncio.CancelledError:
                    raise
                except MediaStreamError:
                    raise
                except Exception:
                    row["capture_error"]="WebRTC desktop frame capture stopped"
                    asyncio.create_task(manager.stop(peer_id))
                    raise MediaStreamError

        try:
            # No third-party STUN/TURN and no application data channels.
            pc=RTCPeerConnection(RTCConfiguration(iceServers=[]))
            row["pc"]=pc
            track=DesktopTrack()
            row["track"]=track

            @pc.on("connectionstatechange")
            async def on_state():
                if pc.connectionState in {"failed","closed"}:
                    await manager.stop(peer_id)

            await asyncio.wait_for(pc.setRemoteDescription(RTCSessionDescription(sdp=sdp,type="offer")),timeout=10)
            pc.addTrack(track)
            answer=await asyncio.wait_for(pc.createAnswer(),timeout=10)
            await asyncio.wait_for(pc.setLocalDescription(answer),timeout=10)
            if peer_id not in self.peers:
                raise RuntimeError("WebRTC peer closed during negotiation")

            async def watchdog():
                try:
                    while peer_id in manager.peers:
                        elapsed=time.monotonic()-row["created"]
                        if rtc_networks()!=networks or elapsed>=MAX_DURATION or (elapsed>=25 and pc.connectionState!="connected"):
                            await manager.stop(peer_id)
                            return
                        await asyncio.sleep(1)
                except asyncio.CancelledError:
                    return

            row["watchdog"]=asyncio.create_task(watchdog())
            return {"peer_id":peer_id,"sdp":pc.localDescription.sdp,"type":"answer"}
        except BaseException:
            await asyncio.shield(self.stop(peer_id))
            raise
