import sys
import subprocess
import os
from PyQt5.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QPushButton, QLineEdit, QLabel, QFileDialog, QTextEdit, QMessageBox,
    QFrame
)
from PyQt5.QtCore import Qt, QThread, pyqtSignal
from PyQt5.QtGui import QFont


# Hilo en segundo plano para ejecutar comandos Git sin congelar la interfaz
class GitWorker(QThread):
    log_signal = pyqtSignal(str)
    finished_signal = pyqtSignal(bool, str)

    def __init__(self, repo_path, commit_message, branch="main"):
        super().__init__()
        self.repo_path = repo_path
        self.commit_message = commit_message
        self.branch = branch

    def run_cmd(self, cmd):
        result = subprocess.run(
            cmd,
            cwd=self.repo_path,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            shell=False
        )
        return result.returncode, result.stdout.strip(), result.stderr.strip()

    def run(self):
        try:
            # 1. Verificar que es un repo git
            code, out, err = self.run_cmd(["git", "rev-parse", "--is-inside-work-tree"])
            if code != 0:
                self.finished_signal.emit(False, "El directorio seleccionado no es un repositorio Git válido.")
                return

            # 2. Detectar rama actual
            code, branch, err = self.run_cmd(["git", "branch", "--show-current"])
            if code == 0 and branch:
                self.branch = branch
            self.log_signal.emit(f"▶ Rama activa: {self.branch}")

            # 3. Git Add
            self.log_signal.emit("▶ Ejecutando: git add .")
            code, out, err = self.run_cmd(["git", "add", "."])
            if code != 0:
                self.finished_signal.emit(False, f"Error en git add:\n{err}")
                return

            # 4. Verificar si hay cambios para commit
            code, status, _ = self.run_cmd(["git", "status", "--porcelain"])
            if not status:
                self.log_signal.emit("ℹ No hay cambios nuevos para hacer commit. Intentando push...")
            else:
                # 5. Git Commit
                self.log_signal.emit(f'▶ Ejecutando: git commit -m "{self.commit_message}"')
                code, out, err = self.run_cmd(["git", "commit", "-m", self.commit_message])
                if code != 0:
                    self.finished_signal.emit(False, f"Error en git commit:\n{err or out}")
                    return
                self.log_signal.emit(out)

            # 6. Git Push
            self.log_signal.emit(f"▶ Subiendo cambios a origin/{self.branch}...")
            code, out, err = self.run_cmd(["git", "push", "origin", self.branch])
            if code != 0:
                self.finished_signal.emit(False, f"Error en git push:\n{err or out}")
                return

            if out:
                self.log_signal.emit(out)
            if err:
                self.log_signal.emit(err)  # Git suele imprimir el progreso del push en stderr

            self.finished_signal.emit(True, "Cambios subidos exitosamente al repositorio.")

        except FileNotFoundError:
            self.finished_signal.emit(False, "Git no está instalado o no se encuentra en el PATH del sistema.")
        except Exception as e:
            self.finished_signal.emit(False, f"Error inesperado: {str(e)}")


class GitHubUploaderApp(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("GitHub Repo Sync")
        self.setMinimumSize(680, 500)
        self.worker = None
        self.init_ui()
        self.apply_styles()

    def init_ui(self):
        central_widget = QWidget()
        self.setCentralWidget(central_widget)
        main_layout = QVBoxLayout(central_widget)
        main_layout.setContentsMargins(28, 24, 28, 24)
        main_layout.setSpacing(18)

        # Título
        title = QLabel("GITHUB REPO SYNC")
        title.setObjectName("titleLabel")
        subtitle = QLabel("Gestiona y sube los cambios de tu proyecto local al repositorio remoto")
        subtitle.setObjectName("subtitleLabel")
        main_layout.addWidget(title)
        main_layout.addWidget(subtitle)

        # Línea separadora metálica
        line = QFrame()
        line.setFrameShape(QFrame.HLine)
        line.setObjectName("separator")
        main_layout.addWidget(line)

        # Selector de directorio
        dir_label = QLabel("Directorio del proyecto (local)")
        dir_label.setObjectName("sectionLabel")
        main_layout.addWidget(dir_label)

        dir_layout = QHBoxLayout()
        dir_layout.setSpacing(10)
        self.path_input = QLineEdit()
        self.path_input.setPlaceholderText("Selecciona la carpeta de tu repositorio Git...")
        self.path_input.textChanged.connect(self.check_repo_status)

        self.browse_btn = QPushButton("Buscar...")
        self.browse_btn.setObjectName("secondaryBtn")
        self.browse_btn.setCursor(Qt.PointingHandCursor)
        self.browse_btn.clicked.connect(self.select_directory)

        dir_layout.addWidget(self.path_input)
        dir_layout.addWidget(self.browse_btn)
        main_layout.addLayout(dir_layout)

        # Estado de la rama
        self.branch_label = QLabel("Estado: Ningún repositorio seleccionado")
        self.branch_label.setObjectName("statusBadge")
        main_layout.addWidget(self.branch_label)

        # Mensaje de commit
        commit_label = QLabel("Mensaje del commit")
        commit_label.setObjectName("sectionLabel")
        main_layout.addWidget(commit_label)

        self.commit_input = QLineEdit()
        self.commit_input.setPlaceholderText("Ej: Actualización de interfaz y corrección de errores")
        main_layout.addWidget(self.commit_input)

        # Consola de salida
        log_label = QLabel("Registro de actividad")
        log_label.setObjectName("sectionLabel")
        main_layout.addWidget(log_label)

        self.log_output = QTextEdit()
        self.log_output.setReadOnly(True)
        self.log_output.setPlaceholderText("Aquí aparecerá el progreso de Git...")
        main_layout.addWidget(self.log_output)

        # Botón principal de subida
        self.push_btn = QPushButton("⬆  Subir cambios al repositorio")
        self.push_btn.setObjectName("primaryBtn")
        self.push_btn.setCursor(Qt.PointingHandCursor)
        self.push_btn.setFixedHeight(44)
        self.push_btn.clicked.connect(self.start_upload)
        main_layout.addWidget(self.push_btn)

    def apply_styles(self):
        self.setStyleSheet("""
            QMainWindow, QWidget {
                background-color: #0D1117;
                color: #E6EDF3;
                font-family: "Segoe UI", "Roboto", "Helvetica Neue", Arial, sans-serif;
                font-size: 13px;
            }
            #titleLabel {
                font-size: 22px;
                font-weight: 700;
                letter-spacing: 2px;
                color: #58A6FF;
            }
            #subtitleLabel {
                font-size: 12px;
                color: #8B949E;
                margin-bottom: 4px;
            }
            #separator {
                border: none;
                height: 1px;
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                    stop:0 #1F6FEB, stop:0.5 #388BFD, stop:1 #161B22);
            }
            #sectionLabel {
                font-weight: 600;
                color: #C9D1D9;
                font-size: 13px;
            }
            #statusBadge {
                color: #79C0FF;
                font-size: 12px;
                padding: 4px 10px;
                background-color: #161B22;
                border: 1px solid #1F3A5F;
                border-radius: 6px;
            }
            QLineEdit {
                background-color: #161B22;
                border: 1px solid #30363D;
                border-radius: 6px;
                padding: 9px 12px;
                color: #E6EDF3;
                selection-background-color: #1F6FEB;
            }
            QLineEdit:focus {
                border: 1px solid #388BFD;
                background-color: #131922;
            }
            QTextEdit {
                background-color: #090C10;
                border: 1px solid #21262D;
                border-radius: 6px;
                padding: 10px;
                color: #A5D6FF;
                font-family: "Consolas", "Courier New", monospace;
                font-size: 12px;
            }
            #secondaryBtn {
                background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                    stop:0 #21262D, stop:1 #161B22);
                border: 1px solid #30363D;
                border-radius: 6px;
                padding: 9px 18px;
                color: #C9D1D9;
                font-weight: 600;
            }
            #secondaryBtn:hover {
                border: 1px solid #58A6FF;
                color: #FFFFFF;
                background: #1C2636;
            }
            #secondaryBtn:pressed {
                background: #111924;
            }
            #primaryBtn {
                background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                    stop:0 #2F81F7, stop:0.5 #1F6FEB, stop:1 #1651B5);
                border: 1px solid #58A6FF;
                border-radius: 8px;
                color: #FFFFFF;
                font-size: 14px;
                font-weight: 700;
                letter-spacing: 0.5px;
            }
            #primaryBtn:hover {
                background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                    stop:0 #4493F8, stop:0.5 #2F81F7, stop:1 #1F6FEB);
                border: 1px solid #79C0FF;
            }
            #primaryBtn:pressed {
                background: #1651B5;
            }
            #primaryBtn:disabled {
                background: #161B22;
                border: 1px solid #30363D;
                color: #484F58;
            }
        """)

    def select_directory(self):
        folder = QFileDialog.getExistingDirectory(self, "Seleccionar directorio del repositorio")
        if folder:
            self.path_input.setText(folder)

    def check_repo_status(self):
        path = self.path_input.text().strip()
        if not path or not os.path.isdir(path):
            self.branch_label.setText("Estado: Ningún repositorio seleccionado")
            return

        git_dir = os.path.join(path, ".git")
        if os.path.isdir(git_dir):
            try:
                res = subprocess.run(
                    ["git", "branch", "--show-current"],
                    cwd=path, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
                )
                branch = res.stdout.strip() or "desconocida"
                self.branch_label.setText(f"Estado: Repositorio válido  |  Rama activa: {branch}")
            except Exception:
                self.branch_label.setText("Estado: Repositorio detectado")
        else:
            self.branch_label.setText("Estado: La carpeta seleccionada no contiene un repositorio .git")

    def log(self, message):
        self.log_output.append(message)

    def start_upload(self):
        repo_path = self.path_input.text().strip()
        commit_msg = self.commit_input.text().strip()

        if not repo_path or not os.path.isdir(repo_path):
            QMessageBox.warning(self, "Atención", "Por favor, selecciona un directorio válido.")
            return

        if not commit_msg:
            commit_msg = "Actualización automática"

        self.log_output.clear()
        self.push_btn.setEnabled(False)
        self.browse_btn.setEnabled(False)
        self.push_btn.setText("Subiendo cambios...")

        self.worker = GitWorker(repo_path, commit_msg)
        self.worker.log_signal.connect(self.log)
        self.worker.finished_signal.connect(self.on_upload_finished)
        self.worker.start()

    def on_upload_finished(self, success, message):
        self.push_btn.setEnabled(True)
        self.browse_btn.setEnabled(True)
        self.push_btn.setText("⬆  Subir cambios al repositorio")

        if success:
            self.log(f"\n✔ {message}")
            QMessageBox.information(self, "Éxito", message)
            self.commit_input.clear()
        else:
            self.log(f"\n✖ {message}")
            QMessageBox.critical(self, "Error", message)


if __name__ == "__main__":
    app = QApplication(sys.argv)
    window = GitHubUploaderApp()
    window.show()
    sys.exit(app.exec_())
