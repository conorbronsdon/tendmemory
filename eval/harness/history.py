"""Read-only driver surface for small synthetic session logs. No store or filesystem access."""


class HistorySurface:
    """Citations are (session, turn), numbered from one within each session."""

    def __init__(self, turns):
        self._sessions = {}
        for turn in turns:
            session = self._sessions.setdefault(turn["session"], [])
            session.append(dict(turn, turn=len(session) + 1))

    def sessions(self):
        return [{"session": key, "turns": len(rows)} for key, rows in self._sessions.items()]

    def search(self, query):
        """Literal case-insensitive matches, in session and turn order."""
        needle = query.strip().casefold()
        if not needle:
            return []
        return [dict(row) for rows in self._sessions.values() for row in rows
                if needle in row["text"].casefold()]

    def read(self, session, first, last):
        """Return a verbatim window, inclusive, clipped at session end."""
        if session not in self._sessions:
            raise ValueError("unknown session")
        if first < 1 or last < first:
            raise ValueError("invalid turn range")
        return [dict(row) for row in self._sessions[session][first - 1:last]]
