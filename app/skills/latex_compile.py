from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Tuple


@dataclass
class LatexCompileSkill:
    """Compile LaTeX with xelatex or external compile script."""

    compile_script: Path | None = None

    def run(self, workdir: Path, tex_file: Path, log_file: Path, try_repair: bool = True) -> Tuple[bool, str]:
        if self.compile_script and self.compile_script.exists():
            cmd = [
                "powershell",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(self.compile_script),
                tex_file.name,
            ]
            proc = subprocess.run(cmd, cwd=str(workdir), capture_output=True, text=True, encoding="utf-8", errors="ignore")
            output = (proc.stdout or "") + (proc.stderr or "")
            log_file.write_text(output, encoding="utf-8")
            if proc.returncode == 0:
                return True, output
            if try_repair:
                self._apply_minimal_repairs(tex_file)
                return self.run(workdir, tex_file, log_file, try_repair=False)
            return False, output

        outputs = []
        for _ in range(2):
            cmd = ["xelatex", "-interaction=nonstopmode", "-halt-on-error", "-file-line-error", tex_file.name]
            proc = subprocess.run(cmd, cwd=str(workdir), capture_output=True, text=True, encoding="utf-8", errors="ignore")
            output = (proc.stdout or "") + (proc.stderr or "")
            outputs.append(output)
            if proc.returncode != 0:
                all_out = "\n".join(outputs)
                log_file.write_text(all_out, encoding="utf-8")
                if try_repair:
                    self._apply_minimal_repairs(tex_file)
                    return self.run(workdir, tex_file, log_file, try_repair=False)
                return False, all_out
        all_out = "\n".join(outputs)
        log_file.write_text(all_out, encoding="utf-8")
        return True, all_out

    def _apply_minimal_repairs(self, tex_file: Path) -> None:
        tex = tex_file.read_text(encoding="utf-8", errors="ignore")
        if "\\begin{document}" not in tex:
            # Keep content but ensure compilable frame.
            body = tex
            tex = (
                "\\documentclass[11pt]{ctexart}\n"
                "\\usepackage[a4paper,margin=2cm]{geometry}\n"
                "\\begin{document}\n"
                + body
                + "\n\\end{document}\n"
            )
        # Remove some dangerous markdown fences or leaked headers.
        tex = tex.replace("```latex", "").replace("```", "")
        lines = [ln for ln in tex.splitlines() if not ln.strip().lower().startswith("thinking process")]
        tex_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
