"""Expose signed Builder reviews through the installed CEE runtime."""

import sqlite3
import sys


def sign_builder_review(runtime, state, arguments):
    if len(arguments) != 3:
        raise ValueError("use builder sign-review RUN ENVELOPE CREDENTIAL")
    run, envelope_file, credential = arguments
    # Load the pinned bundle before any system or user CEE package.
    sys.path.insert(0, str(runtime))
    try:
        from cee import builder, trust
        from cee.__main__ import descriptor
        from cee.registry import Registry

        envelope = descriptor(envelope_file, 8192)
        trust.envelope(envelope)
        payload = envelope["payload"]
        if set(payload) != {"checkpoint", "revision", "evidence", "findings", "closes", "criteria"}:
            raise ValueError("invalid Builder review fields")
        signature = trust.sign(envelope, credential)
        signed = {"envelope": envelope, "signature": signature}
        with Registry(state).connection() as db:
            spec, current = builder.load(db, run)
            builder.review(db, run, spec, current, signed | {"credential": credential})
    except sqlite3.Error as error:
        raise ValueError("unable to validate Builder review against the current registry") from error
    finally:
        sys.path.pop(0)
    return signed
