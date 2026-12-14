// Receives phone cameras over WebRTC. Used by the LED page, the operator panel and the OBS pages on this Mac.
// Signaling rides on the page's one /events stream: OBS gives all its browser sources only 6 connections per host.
// Returns {streams, es}; use es for the page's state events too.
window.ERViewer = function (where, onChange) {
  const id = (crypto.randomUUID ? crypto.randomUUID() : Math.random().toString(36).slice(2)) + '';
  const cfg = {iceServers: [{urls: 'stun:stun.l.google.com:19302'}]};
  const pcs = {}, streams = {};
  const send = (to, data) => fetch('/api/rtc', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({to, from: id, data})}).catch(() => {});
  function drop(cam) {
    if (pcs[cam]) { try { pcs[cam].close(); } catch (e) {} delete pcs[cam]; }
    if (streams[cam]) { delete streams[cam]; onChange(streams); }
  }
  const es = new EventSource(`/events?peer=${encodeURIComponent(id)}&where=${encodeURIComponent(where)}`);
  es.addEventListener('rtc', async e => {
    const m = JSON.parse(e.data), from = m.from;
    try {
      if (m.type === 'offer') {
        drop(from);
        const pc = new RTCPeerConnection(cfg); pcs[from] = pc;
        pc.ontrack = ev => { streams[from] = ev.streams[0] || new MediaStream([ev.track]); onChange(streams); };
        pc.onicecandidate = ev => { if (ev.candidate) send(from, {type: 'ice', c: ev.candidate}); };
        pc.onconnectionstatechange = () => { if (['failed', 'closed'].includes(pc.connectionState) && pcs[from] === pc) drop(from); };
        await pc.setRemoteDescription(m.sdp);
        await pc.setLocalDescription(await pc.createAnswer());
        send(from, {type: 'answer', sdp: pc.localDescription});
      } else if (m.type === 'ice' && pcs[from]) await pcs[from].addIceCandidate(m.c);
      else if (m.type === 'left') drop(from);
    } catch (err) { console.log('rtc', err); }
  });
  return {streams, es};
};
