"""Pengetatan proses signer (review #133 H1b): helper bersama `taos.hardening` (review U4/U5 L7:
daemon `taos run` memakai helper yang sama)."""

from taos.hardening import harden_process

__all__ = ["harden_process"]
