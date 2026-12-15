"""Optional desktop path picker. The server and editor work without Tk."""
import json
import sys


def pick(kind):
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        if kind == "archive":
            return filedialog.askopenfilename(
                parent=root, title="Choose a Galaxy archive",
                filetypes=[("Ansible collection", "*.tar.gz *.tgz")])
        title = "Open playbook project" if kind == "project" else "Choose an Ansible collection or library"
        return filedialog.askdirectory(parent=root, title=title, mustexist=True)
    finally:
        root.destroy()


if __name__ == "__main__":
    print(json.dumps(pick(sys.argv[1])))
