"""# PSU Control Module - Conceptual Integration Plan

## Purpose

Introduce a **PSU control module** into LabDAQ as a **separate supervised service** that is isolated from the Main UI and from the read-side acquisition runtime.

The initial version should be:

- simple enough for a PoC
- robust enough for safety-critical operation
- architected so it can later support more advanced control strategies, device types, and workflows without changing the core system boundaries

This document is intentionally **conceptual**. It focuses on architecture, responsibilities, states, flows, and design recommendations rather than implementation detail.

---

## Core Position

PSU control should **not** be treated as just another acquisition device.

A PSU is an **actuator**, not only a data source.

That means the design must prioritize:

- explicit command authority
- deterministic state transitions
- safe-state recovery
- fault latching
- operator clarity
- process isolation
- supervision and watchdog coverage

The design goal is not merely "device integration". The goal is **controlled and bounded actuation**.

---

## Architectural Direction

### Recommended approach

Add PSU control as a **dedicated service** under the existing **Supervisor**.

This service should:

- own PSU command execution
- own PSU control state
- own safe-state behavior
- own fault handling and latching
- expose status and control through the same system-level control path already used by supervised services
- publish telemetry for UI and diagnostics

This keeps the architecture aligned with the direction already established in the acquisition reliability migration.

---

## Why a Separate Service

A separate service is the correct boundary because PSU control is safety-critical.

### Benefits

- UI crash does not directly affect PSU actuation
- read-side acquisition faults do not directly affect PSU control
- watchdog and restart policy can be specialized for control risk
- the service can always start from a known safe baseline
- all operator actions can be routed through a single authority model
- future control modes can evolve inside the service without changing outer system boundaries

### Key principle

A PSU service restart may be acceptable.

An uncontrolled PSU output continuation or resumption is not.

---

## Architecture Options

## Option A - Embed PSU control inside the Main UI

### Summary
The UI directly owns PSU connections and control logic.

### Pros
- fastest to prototype
- simplest superficially

### Cons
- unsafe for a critical actuator
- UI failures directly threaten control continuity and safety handling
- difficult to supervise properly
- difficult to guarantee deterministic recovery

### Recommendation
Do not use this option.

---

## Option B - Embed PSU control inside the acquisition runtime

### Summary
PSU control runs inside the same runtime as acquisition.

### Pros
- reuses existing service/runtime patterns
- may simplify telemetry sharing

### Cons
- unnecessarily couples actuation to read-side runtime
- makes failure domains less clear
- complicates restart semantics
- can blur responsibility between measurement and control

### Recommendation
Avoid this unless there is a very strong reason to co-locate them. For the conceptual design, this is not preferred.

---

## Option C - Separate PSU control service under Supervisor

### Summary
A dedicated PSU control service is supervised just like other critical runtimes.

### Pros
- strong isolation
- explicit lifecycle ownership
- clearer fault containment
- easy alignment with existing Supervisor-centered architecture
- extensible to future multi-device and advanced control use cases

### Cons
- introduces another service boundary
- requires clear command and telemetry contracts

### Recommendation
This is the preferred architecture.

---

## Recommended Runtime Topology

```mermaid
flowchart LR
  subgraph Ctrl["Control Plane"]
    UI["Main UI"]
    CLI["CLI / emergency control"]
    SUP["Supervisor"]
  end

  subgraph PSUSVC["PSU Control Service"]
    STATE["Control State Machine"]
    SAFE["Safety Kernel"]
    CTRL["Control Logic"]
    DEV["PSU Device Abstraction"]
    TELE["Telemetry / Status Publication"]
    AUDIT["Audit / Event Logging"]
  end

  subgraph OBS["Observation"]
    PLOT["PSU UI / Live Status"]
    DIAG["Diagnostics / Monitoring"]
  end

  UI --> SUP
  CLI --> SUP
  SUP --> PSUSVC

  STATE --> SAFE
  SAFE --> CTRL
  CTRL --> DEV
  DEV --> CTRL

  CTRL --> TELE
  CTRL --> AUDIT

  TELE --> PLOT
  TELE --> DIAG
  
 ```
Relationship to Existing System

The new PSU module should align with the current LabDAQ direction:

Supervisor remains the authority for service lifecycle

the UI remains a client, not the owner of the runtime

the existing internal data/telemetry patterns can be reused conceptually for PSU readbacks and events

the driver ecosystem can be extended with a distinct control-side device abstraction

the current modulith structure remains valid; PSU control becomes a new subsystem within it, not a separate product

The key conceptual distinction is:

acquisition drivers are centered on reading

PSU drivers must be centered on controlled actuation plus readback

Conceptual Module Responsibilities

The PSU control module should be responsible for:

1. Device ownership

The service owns all direct PSU interactions.

2. State ownership

The service is authoritative for current control state.

3. Safety enforcement

All commands pass through safety checks and safe-state logic.

4. Operator command handling

Commands such as arm, start, pause, stop, and e-stop are validated against current state.

5. Telemetry publication

Measured values, state, and faults are made visible to UI and diagnostics.

6. Auditability

Operator actions, transitions, and faults are recorded.

Core Conceptual Subsystems
A. Control State Machine

Defines allowed modes, transitions, and operator actions.

B. Safety Kernel

Applies guards, validates commands, detects unsafe conditions, and forces safe-state transitions.

C. Device Abstraction Layer

Represents different PSU families behind a common conceptual interface.

D. Telemetry Layer

Publishes readbacks, state, and event information to observers.

E. Audit Layer

Persists control-relevant events for later review.

Device Architecture Recommendation

The system should introduce a control-side device model distinct from read-side acquisition devices.

Why

A control device has different concerns:

commandable outputs

enable/disable behavior

limits and interlocks

safe-state fallback behavior

fault clearing semantics

readback validation

A read-side abstraction is usually not enough to model these responsibilities cleanly.

Recommendation

Treat PSU devices as a separate family of drivers conceptually, even if they share some infrastructure patterns with existing drivers.

Initial Functional Scope for PoC

The first version should focus on the smallest useful and safe operating slice.

Include

single PSU control lifecycle

basic arm / enable / start / pause / stop / e-stop workflow

bounded ramping toward a target

readback visibility

fault detection and latching

explicit safe-state behavior

Supervisor-owned lifecycle

operator-visible status and reason text

Defer

advanced control algorithms

complex sequencing

large multi-device orchestration

external feedback regulation

advanced user roles and permissions

highly specialized automation

This keeps the PoC focused and lowers risk.

Control Philosophy for PoC

The initial control behavior should remain conceptually simple:

operator provides a target

system moves toward it in a bounded and predictable way

limits are always enforced

faults move the system to a safe state

resumption is never automatic after critical faults

This allows a usable first version without prematurely locking in a control algorithm strategy.

State Model

The PSU control service should be modeled with explicit states.

Recommended states

IDLE

ARMED

RUNNING

PAUSED

RAMPING_DOWN

FAULT_LATCHED

E_STOP

State meaning
IDLE

Service is not actively driving output. Safe baseline state.

ARMED

Preconditions are satisfied and system is ready, but active output has not started.

RUNNING

Control activity is active and output is enabled.

PAUSED

Output remains under controlled hold, but active progression is paused.

RAMPING_DOWN

System is performing controlled return toward a safe inactive condition.

FAULT_LATCHED

A fault has occurred. Safe action has been taken. Operator acknowledgement is required.

E_STOP

Emergency stop path has been triggered. Immediate safe action has highest priority.

Conceptual State Diagram
Safety Model

Safety behavior must be explicit and conservative.

Core safety rules

Service startup must always begin in a safe state.

Faults must be latched.

Output must never resume automatically after restart or crash.

Operator-facing commands must be validated against state and limits.

The UI must never be a direct authority over hardware state.

Emergency stop must remain distinct from a normal stop.

A service crash may recover to IDLE, but not to active output.

Safe state

Conceptually, safe state means:

output not actively driving the load

active target cleared or neutralized

service state reflects the interruption explicitly

operator can see the reason

further actuation requires explicit re-entry through allowed states

Fault Categories

The exact implementation can vary, but conceptually the system should distinguish at least:

device communication fault

device-reported fault / interlock

stale or invalid readback

invalid command relative to state

numeric/control fault

service-level health failure

emergency stop request

Fault handling principle

Not all errors are equal, but all critical ones must produce:

explicit state transition

safe action

retained reason information

operator acknowledgement requirement

Command Model

Operator actions should be conceptually small and explicit.

Core commands

arm

disarm

start

pause

resume

stop

e-stop

acknowledge fault

query status

Recommended semantics
arm

Prepare the system for control, but do not begin actuation.

start

Begin controlled motion toward target.

pause

Hold controlled state without further progression.

stop

Perform a normal safe stop, conceptually a controlled return.

e-stop

Immediate highest-priority abort path.

acknowledge fault

Clear the latched service state only after the operator has reviewed the condition.

Stop vs E-Stop

This distinction should be preserved clearly.

Stop

A normal operational stop:

deliberate

controlled

orderly

intended to preserve system integrity

E-Stop

An emergency intervention:

immediate

highest priority

can be more abrupt

intended to reduce hazard as fast as possible

These should never be conflated in the conceptual design.

Supervisor Role

The Supervisor should remain the single authority for process ownership.

Supervisor responsibilities conceptually

start and stop PSU service

monitor PSU service health

apply restart policy

surface service state to UI and CLI

keep process ownership and control authority centralized

Restart recommendation

If PSU service restarts after failure:

it must return in a safe inactive state

it must not restore active output automatically

operator must explicitly re-enter operational flow

This is one of the most important design rules.

UI Role

The Main UI should remain a control client and status surface.

UI responsibilities

present operator controls

display authoritative state

display readbacks

display fault and interlock reasons

guide the operator through allowed actions

UI should not

own PSU hardware handles

own control state

assume local state is authoritative

directly determine safety behavior

The UI is important for usability, but it is not the runtime authority.

CLI Role

CLI should remain available as an operational fallback.

Why

A safety-critical control path should not depend entirely on the UI.

CLI is useful for:

emergency intervention

operational recovery

headless diagnosis

supervisor-mediated command execution

Conceptually, PSU control should fit the same philosophy.

Telemetry and Observability

PSU control should publish enough information for operators and diagnostics to understand current behavior.

Telemetry should cover

current service state

current target / active setpoint conceptually

measured readbacks

output status

interlock/fault state

recent events and transitions

Observability principle

Readback visibility must be good enough that an operator can answer:

what is the PSU trying to do

what is it actually doing

is it healthy

if not, why not

Auditability

Audit logging should be part of the conceptual model from the start.

Why

For PSU control, audit is not just debugging support. It is part of operational traceability.

Audit should capture

operator commands

service lifecycle changes

state transitions

faults and interlocks

safe-state actions

key run context

This matters especially if the system is later used in long or high-consequence experiments.

Interaction with Existing Data Flow Concepts

The current system already uses a pub/sub style data flow for measurements and UI sinks.

The PSU module should align with that idea conceptually, but with an important distinction:

telemetry can be published into the broader observation fabric

command authority must remain more controlled than pub/sub

So conceptually:

status and readbacks can fit into the existing observability model

commands should remain explicit and acknowledged through the Supervisor-mediated control path

This preserves both integration and safety clarity.

Conceptual Data and Control Separation

This separation is important:

commands are authoritative and explicit

telemetry is distributable and observable

Recommended User Flow for PoC

A minimal conceptual operator flow:

operator opens PSU panel

system shows current state and health

operator arms the PSU control service

operator starts a controlled action toward a target

operator may pause or stop

system may enter fault state if unsafe conditions arise

operator acknowledges faults explicitly before trying again

This is enough for an initial version without overcomplicating the UX.

Conceptual Mermaid Flow
Extensibility Direction

The PoC should stay simple, but the architecture should leave room for later requirements.

Future extensions may include:

multiple PSU device types

more sophisticated control modes

profile or sequence execution

external measurement-based regulation

richer diagnostics and health modeling

coordination with other supervised services

more formal safety interlock integration

The architecture should therefore preserve these stable boundaries:

Supervisor owns lifecycle

PSU service owns control and safety state

device layer abstracts PSU families

UI remains client-side

telemetry remains observable

commands remain explicit

If those boundaries stay intact, future complexity can be added inside them.

Conceptual Recommendations
Recommendation 1

Treat PSU control as a service, not a widget or a driver extension bolted into the UI.

Recommendation 2

Use a distinct control-device abstraction rather than forcing PSU logic into a read-device model.

Recommendation 3

Make the state machine central to the design.

Recommendation 4

Define safe startup, safe stop, fault latch, and e-stop semantics before implementation.

Recommendation 5

Keep the PoC to bounded ramping and clear operator flow, not advanced algorithms.

Recommendation 6

Allow telemetry integration with existing system patterns, but keep command authority explicit.

Recommendation 7

Ensure any crash or restart returns the system to a safe inactive state, never active output.

Final Summary

The best conceptual integration path is:

add PSU control as a new supervised service

keep it isolated from UI and read-side acquisition runtime

model it around explicit control states

treat safety and fault handling as first-class concerns

reuse existing system direction where appropriate

keep the PoC narrow and robust

preserve architectural boundaries so more advanced control can be added later

The initial version does not need advanced implementation complexity.

It does need:

correct ownership

correct state model

correct recovery model

correct distinction between control and observation

correct separation between operator convenience and system authority
