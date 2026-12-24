---------------------------- MODULE speculation ----------------------------
(***************************************************************************)
(* Model of InterTurnSpeculator in rpent/stateless/duplex_pipeline.py.     *)
(*                                                                         *)
(* While turn k moves the robot, a launch thread may ask the model for     *)
(* turn k+1. The launch takes the lock twice: LaunchStart reads the turn,  *)
(* the prompt renders without the lock, and LaunchPublish stores the new   *)
(* stream. The episode thread can end the turn and begin others between    *)
(* the two steps.                                                          *)
(*                                                                         *)
(* CheckIdentity selects how LaunchPublish decides that its turn is over:  *)
(* TRUE compares the turn context, as the code does. FALSE only asks       *)
(* whether some turn is active; tests/tooling/model_check.py requires that *)
(* variant to break both rules, which shows that the rules can fail.       *)
(***************************************************************************)
EXTENDS Naturals, FiniteSets

CONSTANTS MaxAttempts,   \* turn attempts per episode, retries included
          CheckIdentity

NoAttempt == 0
Attempts == 1..MaxAttempts

VARIABLES
    attempt,     \* the latest turn attempt that began
    active,      \* the attempt whose context is set, or NoAttempt
    streamDone,  \* the model finished writing the active turn
    triggered,   \* the active turn started its launch
    tainted,     \* a robot call failed in the active turn
    rendering,   \* attempts whose launch is rendering a prompt
    open,        \* attempts whose speculative stream is open
    pending,     \* the stream that the next turn may run, or NoAttempt
    ran          \* pairs <<turn attempt, attempt that made its plan>>

vars == <<attempt, active, streamDone, triggered, tainted, rendering, open,
          pending, ran>>

TypeOK ==
    /\ attempt \in Attempts
    /\ active \in {NoAttempt, attempt}
    /\ streamDone \in BOOLEAN /\ triggered \in BOOLEAN /\ tainted \in BOOLEAN
    /\ rendering \subseteq Attempts
    /\ open \subseteq Attempts
    /\ pending \in Attempts \cup {NoAttempt}
    /\ ran \subseteq Attempts \X Attempts

Init ==
    /\ attempt = 1 /\ active = 1
    /\ streamDone = FALSE /\ triggered = FALSE /\ tainted = FALSE
    /\ rendering = {} /\ open = {} /\ pending = NoAttempt /\ ran = {}

(* begin_turn *)
Begin ==
    /\ attempt < MaxAttempts
    /\ attempt' = attempt + 1 /\ active' = attempt + 1
    /\ streamDone' = FALSE /\ triggered' = FALSE /\ tainted' = FALSE

(* on_stream_done *)
StreamDone ==
    /\ active # NoAttempt /\ ~streamDone
    /\ streamDone' = TRUE
    /\ UNCHANGED <<attempt, active, triggered, tainted, rendering, open,
                   pending, ran>>

(* The first locked block of _launch_speculative *)
LaunchStart ==
    /\ active # NoAttempt /\ streamDone /\ ~triggered /\ ~tainted
    /\ triggered' = TRUE
    /\ rendering' = rendering \cup {active}
    /\ UNCHANGED <<attempt, active, streamDone, tainted, open, pending, ran>>

(* The second locked block of _launch_speculative *)
LaunchPublish(source) ==
    LET over == IF CheckIdentity THEN active # source ELSE active = NoAttempt
    IN  /\ source \in rendering
        /\ rendering' = rendering \ {source}
        /\ IF over \/ tainted
           THEN UNCHANGED <<open, pending>>
           ELSE open' = open \cup {source} /\ pending' = source
        /\ UNCHANGED <<attempt, active, streamDone, triggered, tainted, ran>>

(* on_act_completed with a failed call *)
ActFails ==
    /\ active # NoAttempt /\ ~tainted
    /\ tainted' = TRUE
    /\ open' = open \ {pending} /\ pending' = NoAttempt
    /\ UNCHANGED <<attempt, active, streamDone, triggered, rendering, ran>>

(* finish_turn_exec for a turn that ran to its end *)
TurnEnds ==
    /\ active # NoAttempt /\ streamDone
    /\ active' = NoAttempt
    /\ IF tainted
       THEN open' = open \ {pending} /\ pending' = NoAttempt
       ELSE UNCHANGED <<open, pending>>
    /\ UNCHANGED <<attempt, streamDone, triggered, tainted, rendering, ran>>

(* finish_turn_exec for an aborted attempt, then begin_turn for its retry *)
TurnRetries ==
    /\ active # NoAttempt /\ streamDone
    /\ Begin
    /\ open' = open \ {pending} /\ pending' = NoAttempt
    /\ UNCHANGED <<rendering, ran>>

(* pop_and_validate, then begin_turn. The next turn runs the pending plan or, *)
(* when validation rejects it, cancels its stream.                            *)
NextTurn(accept) ==
    /\ active = NoAttempt
    /\ Begin
    /\ pending' = NoAttempt
    /\ open' = open \ {pending}
    /\ ran' = IF accept /\ pending # NoAttempt
              THEN ran \cup {<<attempt', pending>>}
              ELSE ran
    /\ UNCHANGED rendering

Next ==
    \/ StreamDone \/ LaunchStart \/ ActFails \/ TurnEnds \/ TurnRetries
    \/ \E source \in Attempts : LaunchPublish(source)
    \/ \E accept \in BOOLEAN : NextTurn(accept)

Spec == Init /\ [][Next]_vars

(* A turn runs only the plan made during the attempt right before it. *)
CommitsFreshPlan == \A pair \in ran : pair[1] = pair[2] + 1

(* Every open speculative stream can still be cancelled. *)
NoOrphanStream == open \subseteq {pending}
=============================================================================
