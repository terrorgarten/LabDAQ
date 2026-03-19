PLAN NEW:

The core idea should be: the PSU service does not own the truth for system current. It owns actuation. The truth for current comes from the external DMM signal already flowing through your system. The PSU service subscribes to that signal, plans the next target trajectory, and drives the PSU accordingly. The SM15K is a good fit for this because it already supports remote set commands for voltage/current/power, output on/off, watchdog timeout on Ethernet, and status registers for CC/CV/CP, limit conditions, DC-fail, overload, interlock-like conditions, and remote-source state. It also supports master/slave configurations for parallel or series units, which gives you a natural path for later multi-PSU support.

For this first version, I would avoid treating PID as the top-level behavior. The top-level behavior should be a target manager with ramping. Users can change target current and ramp rate during the run. Each change becomes a new trajectory request, not a raw write to the PSU. That keeps operator interaction simple and makes the service predictable.

A good conceptual stack is this:

UI command layer

target/ramp planner

optional PID layer

PSU command adapter

telemetry publisher

The measured current for feedback comes from the message bus, not from the PSU. The PSU can still publish its own measured voltage/current/power and status as auxiliary telemetry, but the control loop should primarily consume the external DMM current signal because that is the variable the users care about operationally. The SM15K manual is explicit that measured output values are actual values and may differ from programmed settings depending on operating mode, which reinforces the idea that the service should close the loop on a measured signal rather than trusting what it last commanded.

A clean starter module split would be:

PSU Device Adapter

Wraps the driver layer

Knows how to connect, set output on/off, apply current or voltage commands, read PSU status, and keep the Ethernet watchdog alive

Hides SM15K-specific command syntax from the rest of the service

Feedback Signal Subscriber

Subscribes to one configured current signal from your existing message bus

Maintains the latest trusted measured current and timestamp

Can later be generalized to accept derived or filtered signals

Target and Ramp Planner

Holds the active requested setpoint

Holds the active ramp rate in A/s

When the user changes setpoint or ramp rate, it updates the active trajectory

Produces a time-evolving internal reference current

PID Module

Optional in the first version, but architecturally present

Takes the ramp planner reference and the measured current

Produces the control output that the PSU adapter will send

Can be bypassed initially if you begin with direct current programming plus ramping

Control Coordinator

Owns the runtime state machine

Decides when planner, PID, and device adapter are active

Applies bounds validation

Handles new operator commands and state transitions

Telemetry Publisher

Publishes service state, active target, active ramp rate, latest measured current, output enabled state, and PSU readbacks back onto the existing observability path

This is what the UI should subscribe to for live display

Multi-Device Coordinator

Not needed for the first device, but keep the boundary

Lets one logical control loop distribute commands to several PSUs later

That gives you a service structure like this:

For the user workflow, I would keep it minimal. In the UI, the user should always see:

the subscribed current signal value from the external DMM

the currently requested setpoint

the active ramp rate in A/s

whether output is on or off

the service state

And the user should be able to do only a few things:

toggle output on/off

enter a new target current

enter a new ramp rate

submit a new target while already running

pause or hold

stop into the configured safe level

That means the UI is really editing the active reference trajectory, not manually jogging hardware.

For the conceptual control behavior, I would make it this simple:

When output is enabled and the service is active, the planner continuously computes an internal target that moves from the current measured value toward the requested setpoint at the current ramp rate. If the user changes the setpoint mid-run, the planner immediately replaces the old final target with the new one. If the user changes ramp rate mid-run, the same trajectory continues but with the new slope. That behavior is simple, intuitive, and consistent with experimental operation.

The role of PID in this first design should be secondary. Since you are using an external DMM as the truth signal, the PID becomes a way to make the PSU command track the planned current better. Conceptually, it should sit between the planner and the device adapter:

planner says: current should now be 82.4 A

subscriber says: measured current is 80.9 A

PID computes the corrective actuation command

device adapter applies it to the PSU

But for the first version, I would keep the PID boundary while allowing a bypass mode. In bypass mode, the planner’s output can be sent more directly to the PSU command path if the device supports stable current programming and that proves good enough. The architecture remains the same either way.

Since you asked to keep safety checks limited to bounds on values used, I would limit the conceptual validation to:

setpoint must be within configured allowed current range

ramp rate must be within configured allowed A/s range

safe level must be within configured allowed range

PID constants, if enabled, must be within configured allowed numeric ranges

output state changes only allowed from valid service states

I would not make this first plan depend on richer fault semantics than that, except for one practical distinction: you still need a configured fallback target level for a normal controlled stop, and you still need a harder fallback if the service loses authority entirely. The SM15K Ethernet watchdog turns output off when valid Ethernet commands stop arriving within the configured timeout, so even if your operational safe level is nonzero, the device-level communication fail path is still "output off". That means your configured nonzero safe level is a managed operating fallback, not a true communications-loss fallback.

So the conceptual state model should reflect both normal ramping and mutable targets during the run. I would use this:

IDLE

ARMED

TRACKING

HOLD

UPDATING_TARGET

SAFE_LEVEL

STOPPED

IDLE means the service exists but is not actively controlling output.

ARMED means the service is ready, feedback subscription is valid, and output may be enabled.

TRACKING means the planner is actively steering toward the current requested setpoint.

HOLD means the current reference is frozen and the service is maintaining the present operating level.

UPDATING_TARGET is a short-lived transitional state entered when the operator submits a new target or ramp rate while already active. In practice this may collapse into TRACKING internally, but conceptually it is useful because the UI can reflect that the trajectory has been redefined.

SAFE_LEVEL means the service is moving toward or maintaining the configured safe level, which may be nonzero.

STOPPED means output is off or inactive after controlled shutdown.

A conceptual state machine for that looks like this:

The main implementation guide, conceptually, is then:

First, define the PSU control service as a standalone process under Supervisor, not a UI-owned component. It should subscribe to the existing message bus for one selected current signal and publish its own service telemetry and PSU readbacks back onto your existing ZMQ/system path. That makes it symmetric with the rest of LabDAQ and keeps UI decoupled.

Second, make the service state authoritative. The UI should not infer ramping locally. It should render whatever the service publishes: current measured signal, active setpoint, active ramp rate, current state, output state, and optionally PSU-side voltage/current/status readbacks.

Third, define the control service around an internal reference trajectory rather than one-shot commands. When the user updates the target or ramp rate during a run, that should replace the active trajectory. This is the central behavior of the module.

Fourth, keep the driver layer narrow. The device adapter should be the only part that knows how to talk SM15K. Everything above it should think in normalized concepts like output enable, set control output, read PSU status, and publish PSU readings. The SM15K supports direct output switching, watchdog configuration, measured output queries, status registers, and master/slave status, so it is fully capable as a backend for that adapter.

Fifth, keep multi-device concerns separate from single-device control. There are two different future cases:

One PID loop controlling a single logical plant across several PSUs. In that case, one planner and one PID produce a total command, and a multi-device coordinator distributes it across devices.

Several independent PSUs each with their own targets, ramp rates, and safe levels. In that case, you want multiple control cells under one service or one orchestration layer, each with its own planner and state.

Those are different abstractions and should not be mixed. The SM15K’s built-in master/slave parallel and series support is useful, but I would still keep your software-level multi-device coordinator conceptually independent of that hardware feature. The hardware feature can become one backend strategy later rather than the top-level architecture.

A good conceptual decomposition for future growth is:

For your initial version, the simplest recommendation is:

one control cell

one subscribed external DMM current signal

mutable target current and ramp rate during operation

one PSU device adapter

optional PID boundary, but allow direct mode first

state machine centered on trajectory updates rather than fixed one-shot ramps

telemetry back to UI over the existing path

That is small enough to build and test, but clean enough to extend into:

external-feedback PID

one loop across multiple PSUs

multiple independent PSUs with different settings

richer status handling later

If you want, the next useful step is for me to turn this into a raw markdown design note you can save directly, with a proposed section structure for your repo docs and the mermaid diagrams already embedded


# EXAMPLE FOR THE SM15 PSU for testing and more context:

Yes. For this SM15K, the control model is straightforward: it exposes a SCPI-like command set over raw TCP/IP on port 8462, with LF as the default terminator. It supports setting voltage, current, power, enabling output, reading measured voltage/current/power, reading status/error queues, and a watchdog that can switch output off if communication stops.

The important PSU concept is this: you do not directly command "deliver whatever current I want into any load". You usually set a voltage target and a current limit. The supply then behaves as a regulated source with limits. If the load is light enough, it stays in CV mode - constant voltage - and holds the programmed voltage. If the load tries to draw more than the allowed current, it transitions to CC mode - constant current - and the output voltage drops as needed to keep current at the programmed limit. This manual explicitly notes that measured output values are not necessarily equal to programmed values, for example if you set 15 V and 5 A but the unit is operating in CC mode, the actual voltage will be below 15 V.

For PSU terms in this device:

CV means constant voltage regulation.

CC means constant current regulation.

CP means constant power regulation.

SOUR:VOLT / SOUR:CURR / SOUR:POW are setpoints or limits.

MEAS:VOLT? / MEAS:CURR? / MEAS:POW? are actual measured outputs.

OUTP ON/OFF enables or disables output.

STAT:REG:A? returns status bits, including CV, CC, CP, voltage limit, current limit, power limit, interlock, RSD, and output state.

For ramping inside your DAQ software, the safest mental model is:

Put the supply in remote for the control channels you need.

Set conservative limits first.

Turn output on.

Ramp the voltage setpoint in small steps.

Read back measured voltage/current and status after each step.

Abort on CC or fault bits if your process requires CV-only behavior.

This device allows CV, CC, and CP remote/local source selection individually via SYST:REM:CV, SYST:REM:CC, and SYST:REM:CP. It also provides queries for max ranges and step size, which is useful for dynamic scaling and for avoiding over-resolution in your ramp generator.

Here is a compact example in Python using PyVISA. This assumes your VISA backend supports raw socket resources like TCPIP::<host>::8462::SOCKET.

import time
from dataclasses import dataclass

import pyvisa


@dataclass
class SM15KStatusA:
    cv: bool
    cc: bool
    cp: bool
    vlim: bool
    ilim: bool
    plim: bool
    dcf: bool
    ot: bool
    acf: bool
    interlock: bool
    rsd: bool
    output_on: bool
    frontpanel_lock: bool


def decode_status_a(value: int) -> SM15KStatusA:
    return SM15KStatusA(
        cv=bool(value & 1),
        cc=bool(value & 2),
        cp=bool(value & 4),
        vlim=bool(value & 8),
        ilim=bool(value & 16),
        plim=bool(value & 32),
        dcf=bool(value & 64),
        ot=bool(value & 256),
        acf=bool(value & 1024),
        interlock=bool(value & 2048),
        rsd=bool(value & 4096),
        output_on=bool(value & 8192),
        frontpanel_lock=bool(value & 16384),
    )


class SM15K:
    def __init__(self, host: str, port: int = 8462, timeout_ms: int = 3000):
        self.rm = pyvisa.ResourceManager()
        self.inst = self.rm.open_resource(f"TCPIP::{host}::{port}::SOCKET")
        self.inst.timeout = timeout_ms
        self.inst.write_termination = "\n"
        self.inst.read_termination = "\n"

    def close(self):
        try:
            self.inst.close()
        finally:
            self.rm.close()

    def write(self, cmd: str) -> None:
        self.inst.write(cmd)

    def query(self, cmd: str) -> str:
        return self.inst.query(cmd).strip()

    def query_float(self, cmd: str) -> float:
        return float(self.query(cmd))

    def query_int(self, cmd: str) -> int:
        return int(self.query(cmd))

    def get_idn(self) -> str:
        return self.query("*IDN?")

    def clear_errors(self) -> None:
        self.write("*CLS")

    def get_error(self) -> str:
        return self.query("SYST:ERR?")

    def set_remote(self) -> None:
        self.write("SYST:REM:CV REM")
        self.write("SYST:REM:CC REM")
        self.write("SYST:REM:CP REM")

    def set_voltage(self, volts: float) -> None:
        self.write(f"SOUR:VOLT {volts:.4f}")

    def set_current_limit(self, amps: float) -> None:
        self.write(f"SOUR:CURR {amps:.4f}")

    def set_power_limit(self, watts: float) -> None:
        self.write(f"SOUR:POW {watts:.4f}")

    def output_on(self) -> None:
        self.write("OUTP ON")

    def output_off(self) -> None:
        self.write("OUTP OFF")

    def meas_voltage(self) -> float:
        return self.query_float("MEAS:VOLT?")

    def meas_current(self) -> float:
        return self.query_float("MEAS:CURR?")

    def meas_power(self) -> float:
        return self.query_float("MEAS:POW?")

    def status_a(self) -> SM15KStatusA:
        raw = self.query_int("STAT:REG:A?")
        return decode_status_a(raw)

    def enable_watchdog(self, timeout_ms: int = 1000) -> None:
        self.write(f"SYST:COMM:WATCHDOG SET,{timeout_ms}")

    def disable_watchdog(self) -> None:
        self.write("SYST:COMM:WATCHDOG STOP")

    def kick_watchdog(self, timeout_ms: int = 1000) -> None:
        self.write(f"SYST:COMM:WATCHDOG SET,{timeout_ms}")


def linear_ramp_supply(
    psu: SM15K,
    v_start: float,
    v_stop: float,
    step: float,
    dwell_s: float,
    current_limit: float,
    power_limit: float | None = None,
    watchdog_ms: int | None = 1000,
):
    psu.clear_errors()
    psu.set_remote()
    psu.set_current_limit(current_limit)

    if power_limit is not None:
        psu.set_power_limit(power_limit)

    psu.set_voltage(v_start)
    psu.output_on()

    if watchdog_ms is not None:
        psu.enable_watchdog(watchdog_ms)

    try:
        sign = 1.0 if v_stop >= v_start else -1.0
        step = abs(step) * sign
        v = v_start

        while (sign > 0 and v <= v_stop) or (sign < 0 and v >= v_stop):
            psu.set_voltage(v)

            if watchdog_ms is not None:
                psu.kick_watchdog(watchdog_ms)

            time.sleep(dwell_s)

            vm = psu.meas_voltage()
            im = psu.meas_current()
            pm = psu.meas_power()
            st = psu.status_a()

            print(
                f"set={v:8.3f} V | meas={vm:8.3f} V {im:8.3f} A {pm:8.3f} W | "
                f"CV={st.cv} CC={st.cc} CP={st.cp} OUT={st.output_on} "
                f"ILIM={st.ilim} PLIM={st.plim} OT={st.ot} INTLK={st.interlock}"
            )

            # Example abort logic:
            if st.ot or st.interlock or st.rsd or st.dcf or st.acf:
                raise RuntimeError("PSU fault/interlock condition detected")

            # Optional: if you require pure CV behavior, abort on CC/CP entry
            if st.cc or st.cp:
                raise RuntimeError("Load forced PSU out of CV mode during ramp")

            v += step

    finally:
        psu.output_off()
        if watchdog_ms is not None:
            psu.disable_watchdog()


if __name__ == "__main__":
    psu = SM15K(host="192.168.0.50")
    try:
        print(psu.get_idn())
        linear_ramp_supply(
            psu=psu,
            v_start=0.0,
            v_stop=12.0,
            step=0.5,
            dwell_s=0.2,
            current_limit=2.0,
            power_limit=20.0,
            watchdog_ms=1000,
        )
    finally:
        psu.close()

What this code is doing, in PSU terms:

SYST:REM:CV REM, SYST:REM:CC REM, SYST:REM:CP REM

These hand over voltage, current, and power programming authority to Ethernet instead of the front panel. The manual says each can be controlled individually and supports remote/local selection.

SOUR:CURR 2.0

This is not "force 2 A always". It is the current ceiling. If the load at your requested voltage would need more than 2 A, the PSU leaves CV and enters CC. Then voltage droops until current equals the limit.

SOUR:POW 20.0

Same idea, but for power. If the operating point would exceed the programmed power, the PSU can enter CP behavior. The status register exposes CP and power-limit related bits.

SOUR:VOLT x

This is your voltage setpoint. During a ramp, this is usually the variable you sweep.

MEAS:VOLT?, MEAS:CURR?, MEAS:POW?

These are the actual output values. In closed-loop DAQ code, these are generally more important than the setpoints because they tell you whether the source is actually delivering what you intended. The manual explicitly distinguishes measured values from programmed values.

STAT:REG:A?

This is the quickest way to understand device state during runtime. Bit 0 = CV, bit 1 = CC, bit 2 = CP, bit 3 = voltage limit, bit 4 = current limit, bit 5 = power limit, and additional bits cover DCF, OT, ACF, interlock, RSD, and output enabled.

OUTP ON

Enables the output stage. The supply has a dedicated command for this.

Watchdog

This is worth integrating into your DAQ. The SM15K watchdog monitors Ethernet communication and disables power output if no valid command arrives within the configured timeout. Any valid command resets the watchdog timer. That is exactly the kind of fail-safe you want in automated ramp software.

A few practical design notes for integrating this into a DAQ stack:

First, separate "commanded ramp" from "verified ramp". Your DAQ scheduler should not assume a step succeeded because SOUR:VOLT was written. It should verify with MEAS:VOLT? and status bits.

Second, use status-driven logic rather than only value-driven logic. For example, if measured voltage is low, that may be because the PSU is in CC mode rather than because communication failed.

Third, initialize conservatively:

set current limit first

optionally set power limit

set voltage to 0

enable remote

output on

then ramp up

Fourth, poll and drain the error queue during development with SYST:ERR?, especially when bringing up your SCPI layer. The manual says invalid commands and illegal settings are stored in a queue of up to 10 entries, and 0,None means empty. *CLS clears it.

Fifth, query max limits and step sizes at startup so your DAQ layer adapts automatically across different SM15K models:

SOUR:VOLT:MAX?

SOUR:CURR:MAX?

SOUR:POW:MAX?

SOUR:VOLT:STEP?

SOUR:CURR:STEP?

SOUR:POW:STEP?

One subtle but important point: a PID loop usually should not be closed around the PSU's own output voltage if the PSU already regulates voltage internally. In most lab automation cases, the PSU is the actuator, not the plant controller. So instead of doing PID on PSU output voltage, you usually do one of these:

open-loop ramp the PSU setpoint, while monitoring response

outer PID loop on some process variable measured by your DAQ, with PSU voltage or current limit as the control output

Examples:

chamber heater power supply: PID on temperature, output command is PSU voltage or power setpoint

electromagnet coil: PID on field sensor, output command is current setpoint or voltage target with current limit

battery fixture: ramp voltage or current based on measurement/state machine, not necessarily PID

If you want, I can turn this into a more production-oriented driver with:

a clean SM15K Python class

async polling thread

watchdog heartbeat

ramp profiles

DAQ callback hooks

fault state machine and logging

Source manual:

Okay that clears a lot for me. Do all PSUs for (in our case superconductive magnets) behave this way? My goal is to implement a alone-service-process into my modular system that will enable users to enter PID constants ramp rate and setpoint in order to ramp the systems with the PSUs (they will differ, but will have unified abstraction layer. 

Can you explain to me how to approach this in detail? Im programmer not physicist.
Thought for a couple of seconds

Not all PSUs behave exactly the same, but almost all programmable bench and industrial supplies follow the same control pattern at the abstraction level that matters for software:

they expose one or more controlled quantities as setpoints

they enforce one or more limits

they report measured quantities

they have operating modes that tell you which loop is currently dominating

they have protection and fault states

So the general answer is yes, the SM15K behavior is representative, but for superconducting magnet systems you need one very important refinement:

A magnet power system is usually not "just a PSU". It is often one of these:

a plain programmable DC supply driving a magnet or coil

a current-regulated power supply specifically designed for magnets

a supply plus external quench protection / dump resistor / interlock chain

a full magnet controller that already contains ramp logic, sweep logic, persistent switch handling, and field-current conversion

Those are materially different from a software architecture perspective.

For superconducting magnets, current is usually the physically meaningful variable, not voltage. Voltage is mostly what the supply uses to force current change through an inductive load. The core plant equation is:

V = L * dI/dt + I * R

For an ideal superconducting coil in driven mode, R is near zero, so:

V ~= L * dI/dt

That means voltage mostly determines how fast current ramps. Current determines magnetic field. This is why magnet systems are commonly operated as current-controlled systems with ramp-rate limits, not as generic voltage ramps.

So your unified abstraction layer should not be built around "set voltage and hope". It should be built around "control a plant whose actuator may be voltage, current, or vendor-specific ramp commands".

The best way to think about this is to separate three layers.

Layer 1 - Device transport and protocol

This is the SCPI or vendor API layer:

connect

write command

query measurement

clear errors

read status

enable/disable output

heartbeat/watchdog

This layer should know nothing about magnets or PID. It only knows how to talk to a specific instrument.

Layer 2 - Power source capability model

This layer normalizes the device into a capability interface. For example:

from dataclasses import dataclass
from enum import Enum, auto
from typing import Protocol, Optional


class RegulationMode(Enum):
    CV = auto()
    CC = auto()
    CP = auto()
    UNKNOWN = auto()


@dataclass
class OutputMeasurement:
    voltage_v: float
    current_a: float
    power_w: float
    mode: RegulationMode
    output_enabled: bool
    faults: list[str]


@dataclass
class DeviceLimits:
    max_voltage_v: float
    max_current_a: float
    max_power_w: Optional[float]
    max_ramp_rate_a_per_s: Optional[float]
    current_resolution_a: Optional[float]
    voltage_resolution_v: Optional[float]


class ProgrammableSource(Protocol):
    def connect(self) -> None: ...
    def disconnect(self) -> None: ...
    def enable_output(self, enable: bool) -> None: ...
    def get_measurement(self) -> OutputMeasurement: ...
    def get_limits(self) -> DeviceLimits: ...
    def clear_faults(self) -> None: ...
    def get_faults(self) -> list[str]: ...

Then define capability mixins:

class SupportsVoltageSetpoint(Protocol):
    def set_voltage(self, volts: float) -> None: ...


class SupportsCurrentSetpoint(Protocol):
    def set_current(self, amps: float) -> None: ...


class SupportsRampRate(Protocol):
    def set_ramp_rate_current(self, amps_per_s: float) -> None: ...


class SupportsTargetCurrentRamp(Protocol):
    def ramp_to_current(self, target_a: float) -> None: ...


class SupportsAbort(Protocol):
    def abort(self) -> None: ...

This lets you support very different hardware without pretending they are identical.

Layer 3 - Magnet service / process controller

This is where your "alone-service-process" should live. It owns:

the state machine

safety policy

ramp planning

optional PID

telemetry publication

command arbitration with the rest of your modular system

This layer should expose user-level concepts:

target current or target field

ramp rate

hold

stop

emergency stop

status

fault reason

persistent-state restore

That is the layer your DAQ UI should talk to.

Now the most important architectural point:

Do not make PID the center of the design.

For superconducting magnet ramping, the dominant control problem is usually not "do PID on PSU output". It is one of these:

command a safe current trajectory

enforce ramp-rate and limit constraints

monitor whether the supply is following

abort safely on faults or unexpected behavior

A lot of magnet ramping is better modeled as trajectory generation plus supervision, not PID.

Where PID does make sense:

outer loop control on magnetic field using a Hall/NMR field sensor

temperature stabilization of something related to the experiment

compensating slow drift using field feedback

controlling a downstream process variable with the magnet as actuator

Where PID usually does not make sense:

directly PID-controlling the PSU output voltage when the PSU already closes that loop

trying to "PID a ramp" when the instrument already supports current regulation and ramp rate

So before implementing a PID service, define the actual controlled variable.

For a magnet system, candidate controlled variables are:

coil current

magnetic field

dI/dt ramp rate

experiment-specific signal

The actuator could be:

PSU current setpoint

PSU voltage setpoint

vendor ramp-to-current command

heater switch or persistent mode logic in more advanced systems

A practical decision table:

If PSU has a proper current setpoint and current regulation:

control in current space

use ramp trajectory generation, not PID, for ordinary ramps

If PSU only has voltage control and current limit:

you can still control current indirectly, but now the plant is more awkward

use a supervisory loop and small voltage adjustments

this may require outer-loop PI or PID depending on dynamics

If instrument already supports "ramp to target current at rate X":

use vendor-native ramping

your service becomes a supervisor, not the low-level controller

If you have field feedback and want field locking:

implement an outer PID around field

inner loop is still source current regulation or device-native ramping

For a superconducting magnet, the usual abstraction you want is this:

@dataclass
class MagnetState:
    target_current_a: float
    actual_current_a: float
    output_voltage_v: float
    ramp_rate_a_per_s: float
    status: str
    faults: list[str]
    mode: str

And your service API should be approximately:

arm()

start_ramp(target_current_a, ramp_rate_a_per_s)

hold()

stop()

abort()

set_pid(...) only if field-lock mode exists

read_state()

That is much cleaner than exposing raw SCPI concepts to users.

How the magnet behaves, from a programmer's perspective

A superconducting magnet is mostly an inductor with unusual constraints.

Inductor behavior:

current cannot change instantly

to change current, you need voltage

higher voltage means faster current change

if inductance is large, current ramps slowly even with significant voltage

Software implication:

the system has memory and inertia

commands take time to realize

readback always lags the setpoint trajectory

aggressive control can overshoot or oscillate if you close the wrong loop

In normal magnet service mode, you usually want deterministic ramps:

generate a target current trajectory

command the actuator accordingly

verify actual current tracks within tolerance

clamp ramp rate

stop on fault/interlock/quench indicators

That is a state machine problem first, and a control problem second.

A good state machine for your service might be:

DISCONNECTED

INITIALIZING

READY

RAMPING

HOLDING

STOPPING

FAULT

ABORTED

With transitions like:

READY -> RAMPING on start command

RAMPING -> HOLDING when target reached

RAMPING -> FAULT on hardware fault or tracking failure

any state -> ABORTED on emergency stop

The internal control loop should run periodically, for example at 5-20 Hz for ordinary magnet ramping unless the hardware dynamics require more. Most PSU and magnet ramps do not need kHz control from Python.

A robust service loop looks like this:

while running:
    hw = source.get_measurement()
    faults = source.get_faults()

    estimator.update(hw)
    state_machine.step(commands, hw, faults, now)

    if state == "RAMPING":
        target = trajectory.value_at(now)
        controller.apply_target(target, hw)

    publisher.publish(snapshot())
    sleep(dt)

Now, how to implement controller.apply_target(...) depends on hardware class.

Case A - current-programmable PSU or magnet supply

Best case.

def apply_target_current(source, target_current_a, max_step_a=0.01):
    meas = source.get_measurement()
    error = target_current_a - meas.current_a

    step = max(-max_step_a, min(max_step_a, error))
    source.set_current(meas.current_a + step)

But if the device supports direct ramp rate, better:

source.set_ramp_rate_current(rate_a_per_s)
source.ramp_to_current(target_current_a)

Then your loop only supervises.

Case B - voltage-programmable supply, current-limited

Now voltage is the actuator, current is the process variable. The plant is inductive, so a PI controller may be appropriate.

A minimal outer PI:

class CurrentPI:
    def __init__(self, kp: float, ki: float, dt: float, v_min: float, v_max: float):
        self.kp = kp
        self.ki = ki
        self.dt = dt
        self.v_min = v_min
        self.v_max = v_max
        self.integral = 0.0

    def update(self, target_i: float, measured_i: float) -> float:
        error = target_i - measured_i
        self.integral += error * self.dt
        v_cmd = self.kp * error + self.ki * self.integral

        if v_cmd > self.v_max:
            v_cmd = self.v_max
        elif v_cmd < self.v_min:
            v_cmd = self.v_min

        return v_cmd

But for magnet ramping, even here, feedforward is often better than pure PID. Since

V ~= L * dI/dt

you can estimate a feedforward voltage for the desired ramp rate:

v_ff = inductance_h * desired_ramp_rate_a_per_s

Then use PI only as trim:

v_cmd = v_ff + kp * error + ki * integral

This is much better than blind PID because it encodes the plant physics.

That gives you a very useful conceptual split:

trajectory planner defines desired current vs time

feedforward computes approximate actuator needed

feedback corrects mismatch

supervisor enforces safety

That is how I would structure it.

Suggested unified abstraction for your modular system

Use a "MagnetActuator" interface, not a "PSU" interface:

class MagnetActuator(Protocol):
    def prepare(self) -> None: ...
    def start(self) -> None: ...
    def stop(self) -> None: ...
    def abort(self) -> None: ...
    def get_state(self) -> MagnetState: ...
    def set_target_current(self, amps: float) -> None: ...
    def set_ramp_rate(self, amps_per_s: float) -> None: ...

Then implement adapters:

Sm15kVoltageControlledMagnetAdapter

CurrentModeSupplyAdapter

VendorNativeMagnetControllerAdapter

Each adapter translates the unified operations into device-specific commands.

For example, for the SM15K adapter:

set_target_current() does not directly exist

you must implement current-target tracking using voltage or current-limit strategies depending on wiring and actual usage

that means the adapter is more than a simple wrapper, it contains control logic

For a true magnet supply:

set_target_current() may map directly to device commands

This is a very strong reason to keep the service layer separate from the raw driver layer.

How to handle PID constants in the user API

Do not expose raw PID constants unless the operating mode actually needs them.

A better user model is:

target current or target field

ramp rate

max voltage

max current

tolerance

optional "control mode"

For advanced mode:

control_mode = trajectory_only | PI_current | PID_field_lock

Then only show PID gains if the selected mode actually uses them.

Most users entering arbitrary PID constants for magnet ramps is a bad product design. It invites unstable behavior.

A safer API:

@dataclass
class RampRequest:
    target_current_a: float
    ramp_rate_a_per_s: float
    current_limit_a: float
    voltage_limit_v: float
    settle_tolerance_a: float = 0.01
    settle_time_s: float = 2.0
    control_mode: str = "trajectory_only"

And for advanced lock mode:

@dataclass
class PIDConfig:
    kp: float
    ki: float
    kd: float
    output_min: float
    output_max: float
    anti_windup: bool = True

Then only attach PIDConfig where needed.

Safety and fault handling

For superconducting magnet infrastructure, software must assume the following can happen:

interlock open

PSU fault

overtemperature

output disabled externally

communication loss

current does not track command

quench-related external signal

persistent switch not in expected state

power fail / restart

Your service should therefore implement:

Heartbeat/watchdog
If supported, use device watchdog. Your process should also have its own internal heartbeat.

Tracking error detection
If target current and measured current diverge too much for too long, stop or fault.

Example:

if abs(target_i - measured_i) > tracking_tol_a:
    tracking_error_time += dt
else:
    tracking_error_time = 0.0

if tracking_error_time > tracking_timeout_s:
    fault("tracking timeout")

Output limit clamping
Never send commands beyond configured safe bounds.

Slew-rate limiting
Never change target instantaneously in software. Always use a rate limiter, even if the user requests a jump.

def slew_limit(current_target, requested_target, max_rate, dt):
    max_delta = max_rate * dt
    delta = requested_target - current_target
    if delta > max_delta:
        delta = max_delta
    elif delta < -max_delta:
        delta = -max_delta
    return current_target + delta

Latched fault state
Do not auto-recover from serious faults without explicit operator action.

Persistent logging
Every state transition, command, measured current, measured voltage, and fault reason should be logged.

How to think about tuning without being a physicist

You do not need to be a physicist to build the architecture. You only need a minimal plant model and disciplined interfaces.

For basic magnet control, assume:

current is the main controlled variable

voltage is the actuator needed to change current

inductance causes lag

hard safety limits matter more than aggressive response

That already gets you very far.

A practical tuning progression:

Phase 1 - no PID

implement trajectory generator

command slow ramps

verify measurement and state machine

enforce current/voltage/ramp limits

collect telemetry

Phase 2 - feedforward

estimate inductance L

use V_ff = L * dI/dt

improve tracking for voltage-actuated supplies

Phase 3 - add PI trim

use PI around current tracking only if needed

start with small kp, tiny ki, no kd

many physical systems do not need derivative term, especially with noisy measurements

Phase 4 - advanced outer loop

PID on field or experimental signal if the application needs locking

That is the correct order. Not PID first.

A concrete architecture I would recommend

Process layout:

one hardware driver per PSU type

one magnet adapter per hardware family

one service process per controlled magnet channel

one telemetry bus for state publication

one command bus or RPC interface for UI/API

Internal components of each service:

driver

capability model

state machine

trajectory generator

controller

fault manager

telemetry logger

Rough code skeleton:

class MagnetService:
    def __init__(self, actuator, config, logger):
        self.actuator = actuator
        self.config = config
        self.logger = logger
        self.state = "INITIALIZING"
        self.requested_target_a = 0.0
        self.active_target_a = 0.0
        self.ramp_rate_a_per_s = config.default_ramp_rate_a_per_s
        self.controller = self._make_controller(config)
        self.last_update = None

    def command_start_ramp(self, target_a: float, rate_a_per_s: float):
        self.requested_target_a = target_a
        self.ramp_rate_a_per_s = rate_a_per_s
        self.state = "RAMPING"

    def command_hold(self):
        self.requested_target_a = self.actuator.get_state().actual_current_a
        self.state = "HOLDING"

    def command_abort(self):
        self.actuator.abort()
        self.state = "ABORTED"

    def update(self, now: float):
        hw = self.actuator.get_state()

        if hw.faults:
            self.actuator.abort()
            self.state = "FAULT"
            return

        dt = 0.1 if self.last_update is None else now - self.last_update
        self.last_update = now

        if self.state == "RAMPING":
            self.active_target_a = slew_limit(
                self.active_target_a,
                self.requested_target_a,
                self.ramp_rate_a_per_s,
                dt,
            )
            self.controller.apply(self.active_target_a, hw, dt)

            if abs(hw.actual_current_a - self.requested_target_a) < self.config.settle_tolerance_a:
                self.state = "HOLDING"

        elif self.state == "HOLDING":
            self.controller.apply(self.requested_target_a, hw, dt)

For controller variants:

TrajectoryOnlyController

CurrentPIController

FieldPIDController

VendorNativeRampController

This pattern scales very well.

For your specific SM15K-style devices

Based on the manual, the SM15K exposes:

setpoints for voltage, current, power

measurement of actual output

status bits for CV/CC/CP and faults

output control

watchdog support

That means it is usable as a backend in your framework, but whether it is a good direct magnet controller depends on your actual circuit and operating mode. If your magnet workflow really needs controlled current ramps, a supply with explicit current ramp primitives is much easier to integrate cleanly than a generic PSU.

So the concise engineering answer is:

do not assume all PSUs are identical

do assume most can be normalized into a common capabilities model

design your service around magnet-centric abstractions, not PSU-centric abstractions

treat ordinary ramps as trajectory generation plus supervision

add PID only for the cases that truly need feedback control

separate driver, adapter, controller, and service-state-machine layers

If useful, the next step is for me to draft a concrete Python architecture for this, with interfaces, dataclasses, a state machine, and one sample SM15K adapter plus one "ideal current-source" adapter so you can use it as the basis of your modular system.






# ALL LOWER IS A LEGACY PLAN FOR ARCHIVAL WE WILL BE GOIGN WIT HSEPARATe sERVICE:"""# PSU Control Module - Conceptual Integration Plan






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

The current system already uses a pub/sub style data flow for measurements and downstream services.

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
