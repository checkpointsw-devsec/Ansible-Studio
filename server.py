"""Launch Playbook Studio from a source checkout."""
from studio.server import Handler, PROJECT, ROOT, ProjectSessions, Studio, main

__all__ = ["Handler", "PROJECT", "ROOT", "ProjectSessions", "Studio", "main"]

if __name__ == "__main__":
    main()
