# TargetHub Team Adoption and Access-Control Playbook

This document is a practical pitch, objection guide and explanation aid for teams considering
TargetHub. It is intentionally direct about what TargetHub does, what it does not do, and what
additional network controls are needed for strict physical isolation.

## One-sentence explanation

> TargetHub is the shared front door for finding, reserving and operating lab hardware without
> accidental clashes, hidden setup knowledge or uncoordinated power, flashing and debugger actions.

## What to say first

TargetHub is not being introduced to remove familiar engineering tools. It adds one visible,
repeatable workflow around them:

```text
Discover target -> reserve it -> open an authorized capability -> work -> release/expire -> cleanup
```

The goal is:

- fewer conflicts over the same board;
- faster setup and onboarding;
- consistent access from browser, CLI and VS Code;
- reliable handover between engineers;
- a clear record of who owned the target and which supported actions were attempted.

## “Is TargetHub only a booking system?”

No. A team chat or booking sheet is an announcement. TargetHub is an enforceable workflow around
that announcement.

A message such as “I am using Board 7 for one hour” cannot technically stop another person from:

- opening the serial port;
- powering the board off;
- flashing firmware;
- starting a debugger;
- opening SSH or another TCP service.

TargetHub connects the reservation to real operations:

- it verifies the signed-in user;
- it verifies the target reservation and its owner;
- it creates a target/session-specific operation;
- it dispatches the operation to the configured Agent;
- it prevents competing TargetHub sessions from owning the same hardware;
- it closes supported Agent-side sessions when the reservation or session ends;
- it records supported audit, power, deployment and reservation events.

In short:

> A chat message asks people to cooperate. TargetHub makes cooperation part of the connection
> workflow.

## “Our chat process works. Why should we change?”

Fair answer:

> If chat coordination works perfectly, keep it. TargetHub becomes useful when the cost of one
> mistake is larger than the cost of adoption.

Ask the team:

1. Has someone powered off, reset or flashed a board while another engineer was using it?
2. Has setup time been lost locating a rig, IP address, COM port, command or password?
3. Has a reservation been forgotten in an old message thread?
4. Was a handover completed without confirming that the old serial, SSH or debugger session ended?
5. Can a new engineer use the board without asking three people?
6. Can the team see which board is actually available now?
7. Can work continue when the person who “knows the setup” is unavailable?
8. Is the process consistent across browser, CLI, scripts and debugger tools?

If every answer is “no,” migration is not urgent. If even one is “yes,” TargetHub provides
measurable value.

## What is a capability?

A capability is a feature a user can open after reserving a target:

| Capability | User-facing purpose |
| --- | --- |
| Serial Console | Board logs and command input through a COM/USB-serial device |
| Power Control | ON/OFF/cycle/status through the configured DD endpoint |
| SSH Terminal — Browser | Interactive SSH shell inside the TargetHub webpage |
| Telnet Terminal — Browser | Interactive Telnet shell inside the TargetHub webpage |
| SFTP/FTP Files — Browser | Future browser file transfer; not yet implemented |
| Raw TCP Tunnel — Advanced | Generic local-port/stdin forwarding for external clients |
| Debugger Tunnel — GDB/J-Link | GDB/OpenOCD/J-Link workflows through an Agent-controlled tunnel |
| Deploy | Validated artifact deployment through an allowlisted Agent command |

A capability is different from a resource:

```text
Capability = what the user may do
Resource   = the actual endpoint TargetHub uses
```

Examples of resources are COM4, DD endpoint 6, and `192.168.2.220:22`.

## Old network implementation: raw tunnel

The original network capability is a **generic raw tunnel**.

```text
Local tool -> local port -> TargetHub -> Agent -> fixed board/service port
```

TargetHub moves bytes but does not interpret SSH, Telnet, GDB or SFTP.

### Typical SSH use

```bash
targethub tunnel <session-id> --local-port 2222
ssh -p 2222 user@127.0.0.1
```

This remains valuable because it preserves:

- existing command-line SSH workflows;
- GDB/OpenOCD/J-Link access;
- vendor software expecting a TCP port;
- scripts and specialist tools;
- future protocols that TargetHub does not yet understand directly.

Its disadvantage is that ordinary users need local-port and external-client knowledge.

## New implementation: browser SSH and Telnet

The new capabilities terminate the protocol on the Agent:

```text
Browser terminal -> TargetHub -> Agent -> SSH/Telnet board
```

The browser has no local-port setup. The Agent opens a real SSH or Telnet session and relays
terminal input/output to the webpage.

| Raw tunnel | Browser SSH/Telnet |
| --- | --- |
| Generic TCP pipe | Protocol-aware terminal |
| External client required | Works in TargetHub webpage |
| No browser credential form | SSH username/password/key form |
| Useful for automation and advanced tools | Easier for normal interactive use |
| Moves opaque bytes | Handles shell, resize, reconnect and host-key pinning |
| Terminal protocol is external client’s responsibility | Agent manages terminal protocol |

## Why keep both old and new capabilities?

They solve different jobs:

- **Browser SSH**: convenient interactive shell.
- **Browser Telnet**: convenient interactive Telnet terminal.
- **Raw tunnel**: advanced external clients, scripts, GDB, OpenOCD, vendor tools and future protocols.

Removing the raw tunnel would break advanced workflows. Hiding the difference would create even
more confusion. The names should clearly distinguish:

1. **SSH Terminal — Browser**
2. **Telnet Terminal — Browser**
3. **Raw TCP Tunnel — Advanced**
4. **Debugger Tunnel — GDB/J-Link**

For the raw tunnel, use this description:

> For advanced CLI, SSH, GDB, SFTP/FTP or vendor clients. It opens a local TCP pipe and does not
> provide a browser terminal.

## One capability for SSH, Telnet, FTP/SFTP and GDB?

No. One generic name would be misleading because the protocols have different behavior and security
requirements.

| Need | Current TargetHub support |
| --- | --- |
| SSH in browser | Yes |
| Telnet in browser | Yes |
| Raw SSH/Telnet for an external client | Yes |
| GDB/J-Link through a controlled tunnel | Yes, after hardware/tool configuration |
| Browser SFTP | Not implemented |
| Browser FTP | Not implemented |
| Upload/download through an external client | Protocol/tool dependent |

FTP often requires separate control and passive data connections. SFTP requires an SSH-based
file system, path authorization, upload/download limits and safe overwrite/delete rules. A working
SSH terminal does not automatically mean a safe file-transfer interface.

## Access control: simple common flow

Every TargetHub-managed operation follows the same idea:

```text
User signs in
  -> TargetHub checks role and team
  -> TargetHub checks reservation owner and validity
  -> TargetHub creates a session-bound operation
  -> Agent checks the session/resource binding
  -> operation reaches the fixed configured endpoint
  -> session/reservation close triggers cleanup
```

Another user cannot open a session merely by guessing another session ID. The reservation, session,
Agent, resource and operation are checked together.

## Access control by capability

### Serial Console

```text
User -> TargetHub -> Agent -> fixed COM/USB device -> board
```

- A target is mapped to one fixed serial resource, such as COM4.
- One TargetHub session owns that device at a time.
- Another TargetHub session cannot open the same resource concurrently.
- Release, expiry or session close releases the port.
- Missing/unplugged resources are reported unavailable.

The Agent machine must restrict ordinary users from directly opening COM4.

### Power Control

```text
User -> TargetHub -> DD server -> configured relay -> board
```

- The target points to one fixed DD hub, node and endpoint.
- The user cannot select an arbitrary relay in a normal session.
- DD credentials remain server-side.
- Cycle/reset verifies OFF before returning power ON.

The DD API should be reachable only by the TargetHub server, not by user laptops.

### SSH Terminal — Browser

```text
Browser -> TargetHub -> Agent -> fixed SSH host/port -> board
```

Controls include:

- active reservation and session ownership;
- fixed Agent-side destination;
- mandatory SSH host-key fingerprint verification;
- Agent-specific AES-256-GCM credential envelope;
- credentials consumed once and removed;
- monotonic connection generation to reject stale actions;
- bounded reconnect without credential replay;
- no terminal transcript, download or search;
- cleanup on close, expiry, failure or reservation release.

The host-key fingerprint verifies the board’s identity. It is not the user’s login key and does not
replace the username/password.

### Telnet Terminal — Browser

```text
Browser -> TargetHub -> Agent -> fixed Telnet host/port -> board
```

It uses the same reservation, Agent and cleanup checks. Telnet traffic is not encrypted between
Agent and board, so it must remain on an isolated trusted lab network.

### Raw TCP Tunnel — Advanced

The Agent connects only to its configured destination. The user does not get to replace the host or
port. The Agent closes the socket when the session/reservation ends.

This provides controlled routing, but TargetHub cannot inspect or authorize every operation inside
an opaque protocol stream.

### Debugger Tunnel — GDB/J-Link

```text
GDB/VS Code -> TargetHub tunnel -> Agent -> helper GDB server -> board
```

- Helper commands come from an Agent-local allowlist.
- The Hub/user cannot supply arbitrary shell commands.
- The debugger server remains Agent-controlled.
- Session cleanup closes the tunnel and stops the helper process.

Ordinary users must not have interactive access to the Agent host, J-Link USB device or local GDB
port. Otherwise they can bypass TargetHub.

### Future SFTP/FTP Files — Browser

The future implementation should add:

- reservation/session ownership;
- SSH host-key verification;
- one-time credential handling;
- allowed remote roots and path checks;
- upload/download size limits;
- overwrite/delete policy;
- transfer audit and cleanup;
- safe passive-port handling for FTP.

## Honest access-control statement

Do not promise:

> Nobody can ever bypass TargetHub.

Say:

> TargetHub enforces the team’s agreed access path. It verifies reservation ownership and controls
> supported Agent actions. Absolute prevention of determined local or network bypass requires a
> private board network and a locked Agent/gateway host.

This distinction is important:

- **TargetHub control** protects traffic that goes through TargetHub.
- **Network/perimeter control** prevents users from reaching the board without TargetHub.

Both layers are required for strict exclusivity.

## The Agent host must not be a normal user workstation

If ordinary users can RDP/SSH into the host that has board/VLAN access, they may run direct SSH,
Telnet, GDB or serial tools outside TargetHub.

The safer design is:

```text
User workstation: TargetHub webpage/CLI only, no board VLAN
Dedicated Agent host: board VLAN/USB/J-Link, no ordinary user login
```

On the Agent host:

- restrict RDP/SSH to infrastructure administrators;
- remove normal users from Administrators;
- restrict COM/USB/J-Link access;
- keep debugger ports local;
- do not expose the board VLAN to user laptops;
- keep board credentials away from normal users;
- audit interactive Agent-host logins.

Administrators remain trusted infrastructure operators and must use an explicit, auditable
break-glass process.

## Phased adoption without disturbing everything

### Phase 1 — No disruption

- Register existing targets.
- Add current serial and power resources.
- Keep direct troubleshooting routes temporarily.
- Gather setup, conflict and handover feedback.

### Phase 2 — Preferred path

- Require reservations in TargetHub.
- Encourage browser serial and browser SSH/Telnet.
- Keep raw tunnels for GDB and specialist clients.
- Document temporary exceptions.

### Phase 3 — Controlled path

- Move board traffic to private rig VLANs.
- Block direct user-to-board routes.
- Restrict Agent host login.
- Stop sharing board credentials with normal users.

### Phase 4 — Enforced path

- TargetHub becomes the normal engineering access path.
- Direct debugger/network routes are restricted.
- Emergency administrative access is audited and time-limited.

No complete network rebuild is needed on day one. Hardening can be added rig by rig.

## Short executive pitch

> TargetHub turns scattered lab hardware into a schedulable, discoverable and supportable engineering
> service. Engineers retain the CLI and debugger tools they already use, while reservations, Agent
> routing and cleanup reduce conflicts and hidden setup knowledge. Stronger VLAN isolation can be
> introduced later where strict access control justifies the investment.

## Humorous examples and ready replies

### English

> **Open land:**
> “Agreed: a locked front gate cannot secure a field with three open side paths. TargetHub provides
> the agreed front gate, identity and booking record. VLANs and restricted gateways are the fences.
> They solve a different problem.”

> **Parking:**
> “TargetHub is the parking attendant and reservation board. If someone drives a tractor through
> the neighbouring field, that is a perimeter decision, not a parking-app failure.”

> **Restaurant:**
> “TargetHub tells us who booked Table 7. If someone enters the kitchen through a service door, lock
> the kitchen too.”

> **Meeting room:**
> “A calendar reservation is not a force field. It prevents normal people fighting over the room;
> it is not a security wall.”

> **Cricket:**
> “TargetHub is the umpire and scorecard. It is not the stadium wall.”

> **WhatsApp:**
> “If a WhatsApp message can stop two engineers from flashing the same board simultaneously, we
> should replace traffic lights with WhatsApp groups.”

> **Cost:**
> “We can build Fort Knox for a ₹40,000 board. First, let us decide whether the daily problem is a
> hostile heist or two engineers repeatedly resetting the same hardware.”

### Hindi / Hinglish

> “TargetHub मुख्य दरवाज़ा, booking और activity register है। अगर हर दिशा से entry रोकनी है, तो VLAN,
> firewall और restricted RIG access चाहिए। दीवार महँगी हो सकती है; रोज़ का झगड़ा free में मिलता है।”

> “TargetHub parking receipt देता है, tank-proof barricade नहीं। सही जगह park करना discipline है;
> tank लाने के लिए अलग security budget चाहिए।”

> “Chat में ‘मैं use कर रहा हूँ’ लिखना announcement है। TargetHub वही rule actual connection पर
> enforce करता है। Note कहता है ‘टच मत करना’; system कहता है ‘busy है, session नहीं मिलेगा।’”

> “TargetHub umpire है, LOC नहीं। Match साफ़ चलाने में मदद करेगा; border का security design अलग होता है।”

### Marathi

> “TargetHub मुख्य दरवाजा, booking register आणि activity record आहे. सर्व बाजूंनी entry बंद
> करायची असेल तर VLAN, firewall आणि restricted RIG access लागेल.”

> “दरवाज्याला कुलूप लावलं म्हणजे संपूर्ण शेत सुरक्षित होत नाही. पण booking register तरी असू द्या,
> नाहीतर प्रत्येकजण ‘मी दोन मिनिटांत येतो’ म्हणत चार तास बसतो.”

> “TargetHub table booking आहे. बाजूच्या खिडकीतून कुणी घुसणार असेल तर तो restaurant design चा प्रश्न
> आहे, booking app चा नाही.”

> “TargetHub पंच आणि scorecard आहे; compound wall नव्हे.”

> “TargetHub प्रथम harmony आणतो; hard isolation लागला तर architecture नंतर आणता येते. आधी orchestra
> चालू करून मग खुर्च्या bolt करायला हरकत नाही.”

## Handling likely objections

### “We already coordinate successfully in chat.”

> Keep the collaboration. Add TargetHub where chat stops: the actual connection, exclusivity check,
> tool selection and cleanup.

### “Why are we paying for reservation when direct access works?”

> The reservation is not the main product. It is the authorization token attached to real serial,
> SSH, power, deploy and debugger operations.

### “Will TargetHub slow experts down?”

> Experts keep raw tunnels and familiar clients. The target and its validated configuration become
> easier to discover, while browser access helps ordinary workflows.

### “Why not allow direct board access and still use TargetHub?”

> During migration, that is reasonable. It reduces adoption risk. Do not call that hard isolation;
> label it the preferred-path phase. Add VLAN/firewall restrictions where risk and cost justify it.

### “Then this does not provide security.”

> It provides authorization and controlled workflow for the TargetHub access path. Physical and
> network bypass prevention is a separate security layer. Combining them provides strict control.

## Adoption trial

Use one real target for a two-week comparison:

1. Keep existing direct access available.
2. Ask engineers to reserve through TargetHub first.
3. Track conflicts and setup time.
4. Track failed handovers and stale sessions.
5. Measure how long a new engineer needs to start work.
6. Review the evidence with the team.
7. Adopt, modify or stop based on measured value.

## Final closing statement

> TargetHub’s primary value is not a booking calendar. It is turning scattered lab hardware into a
> visible, schedulable and repeatable engineering service. It coordinates people and controls the
> access path it manages. Where a team requires absolute isolation from every alternate route,
> VLANs and restricted gateway machines complete the design.
