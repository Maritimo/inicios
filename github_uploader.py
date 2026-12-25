import os
import sys
import subprocess
import requests
from PyQt5.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QPushButton, QLineEdit, QLabel, QFileDialog, QTextEdit, QMessageBox,
    QFrame, QTabWidget, QListWidget, QListWidgetItem, QCheckBox, QComboBox
)
from PyQt5.QtCore import Qt, QThread, pyqtSignal


GITHUB_API = "https://api.github.com"


def mask_token(text, token):
    if token and text:
        return text.replace(token, "***")
    return text or ""


def inject_token_url(url, token):
    if token and url.startswith("https://") and "@" not in url.split("https://", 1)[1].split("/", 1)[0]:
        return url.replace("https://", f"https://{token}@", 1)
    return url


# -------------------- HILO: GIT PUSH / PULL / SYNC --------------------
class GitSyncWorker(QThread):
    log_signal = pyqtSignal(str)
    finished_signal = pyqtSignal(bool, str)

    def __init__(self, repo_path, mode="push", commit_message="", token="", auto_retry_fetch_first=True):
        super().__init__()
        self.repo_path = repo_path
        self.mode = mode  # "push" | "pull"
        self.commit_message = commit_message
        self.token = token
        self.auto_retry_fetch_first = auto_retry_fetch_first

    def run_cmd(self, cmd, env=None):
        res = subprocess.run(
            cmd, cwd=self.repo_path, env=env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, shell=False
        )
        return res.returncode, res.stdout.strip(), res.stderr.strip()

    def get_remote_url(self):
        code, url, _ = self.run_cmd(["git", "remote", "get-url", "origin"])
        return url if code == 0 else ""

    def pull_rebase(self, branch):
        remote_url = self.get_remote_url()
        target = inject_token_url(remote_url, self.token) if remote_url else "origin"
        self.log_signal.emit(f"▶ git pull --rebase origin {branch}")
        code, out, err = self.run_cmd(["git", "pull", "--rebase", target, branch])
        if out:
            self.log_signal.emit(mask_token(out, self.token))
        if err:
            self.log_signal.emit(mask_token(err, self.token))

        if code != 0:
            # Abortar rebase incompleto para evitar dejar el árbol en estado roto
            self.log_signal.emit("⚠ Conflicto o error en rebase. Ejecutando git rebase --abort...")
            self.run_cmd(["git", "rebase", "--abort"])
            return False, (
                "Conflictos al sincronizar (pull --rebase). Se abortó el rebase para proteger tu copia.\n"
                "Resuelve los conflictos manualmente en consola o tu editor y reintenta."
            )
        return True, ""

    def push_branch(self, branch):
        remote_url = self.get_remote_url()
        target = inject_token_url(remote_url, self.token) if remote_url else "origin"
        self.log_signal.emit(f"▶ git push origin {branch}")
        code, out, err = self.run_cmd(["git", "push", target, branch])
        combined = f"{out}\n{err}".strip()
        if out:
            self.log_signal.emit(mask_token(out, self.token))
        if err:
            self.log_signal.emit(mask_token(err, self.token))
        return code, combined

    def run(self):
        try:
            code, _, _ = self.run_cmd(["git", "rev-parse", "--is-inside-work-tree"])
            if code != 0:
                self.finished_signal.emit(False, "El directorio no es un repositorio Git válido.")
                return

            code, branch, _ = self.run_cmd(["git", "branch", "--show-current"])
            branch = branch or "main"
            self.log_signal.emit(f"▶ Rama activa: {branch}")

            if self.mode == "pull":
                ok, err_msg = self.pull_rebase(branch)
                if not ok:
                    self.finished_signal.emit(False, err_msg)
                    return
                self.finished_signal.emit(True, f"Repositorio sincronizado con origin/{branch}.")
                return

            # Modo push: add -> commit -> push (con reintento automático ante fetch first)
            self.log_signal.emit("▶ git add .")
            code, _, err = self.run_cmd(["git", "add", "."])
            if code != 0:
                self.finished_signal.emit(False, f"Error en git add:\n{mask_token(err, self.token)}")
                return

            code, status, _ = self.run_cmd(["git", "status", "--porcelain"])
            if status:
                self.log_signal.emit(f'▶ git commit -m "{self.commit_message}"')
                code, out, err = self.run_cmd(["git", "commit", "-m", self.commit_message])
                if code != 0:
                    self.finished_signal.emit(False, f"Error en git commit:\n{mask_token(err or out, self.token)}")
                    return
                if out:
                    self.log_signal.emit(mask_token(out, self.token))
            else:
                self.log_signal.emit("ℹ Sin cambios nuevos para commit.")

            code, combined = self.push_branch(branch)
            fetch_first_detected = (
                "fetch first" in combined.lower()
                or "non-fast-forward" in combined.lower()
                or "rejected" in combined.lower()
            )

            if code != 0 and self.auto_retry_fetch_first and fetch_first_detected:
                self.log_signal.emit("↻ Detectado 'fetch first'. Sincronizando cambios remotos y reintentando push...")
                ok, err_msg = self.pull_rebase(branch)
                if not ok:
                    self.finished_signal.emit(False, err_msg)
                    return

                code, combined = self.push_branch(branch)
                if code != 0:
                    self.finished_signal.emit(False, f"Error en git push tras sincronizar:\n{mask_token(combined, self.token)}")
                    return

                self.finished_signal.emit(True, "Cambios sincronizados y subidos correctamente.")
                return

            if code != 0:
                self.finished_signal.emit(False, f"Error en git push:\n{mask_token(combined, self.token)}")
                return

            self.finished_signal.emit(True, "Cambios subidos correctamente.")
        except FileNotFoundError:
            self.finished_signal.emit(False, "Git no está instalado o no está en el PATH.")
        except Exception as e:
            self.finished_signal.emit(False, f"Error inesperado: {mask_token(str(e), self.token)}")


# -------------------- HILO: CLONAR REPOSITORIO --------------------
class GitCloneWorker(QThread):
    log_signal = pyqtSignal(str)
    finished_signal = pyqtSignal(bool, str, str)

    def __init__(self, clone_url, dest_dir, token=""):
        super().__init__()
        self.clone_url = clone_url
        self.dest_dir = dest_dir
        self.token = token

    def run(self):
        try:
            url = inject_token_url(self.clone_url, self.token)
            repo_name = self.clone_url.rstrip("/").split("/")[-1].replace(".git", "")
            target_path = os.path.join(self.dest_dir, repo_name)

            self.log_signal.emit(f"▶ Clonando {self.clone_url} en {target_path}...")
            res = subprocess.run(
                ["git", "clone", url, target_path],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, shell=False
            )
            if res.returncode != 0:
                msg = mask_token(res.stderr or res.stdout or "Error al clonar", self.token)
                self.finished_signal.emit(False, msg.strip(), "")
                return

            if res.stdout.strip():
                self.log_signal.emit(mask_token(res.stdout.strip(), self.token))
            if res.stderr.strip():
                self.log_signal.emit(mask_token(res.stderr.strip(), self.token))
            self.finished_signal.emit(True, f"Repositorio clonado en:\n{target_path}", target_path)
        except FileNotFoundError:
            self.finished_signal.emit(False, "Git no está instalado o no está en el PATH.", "")
        except Exception as e:
            self.finished_signal.emit(False, f"Error al clonar: {mask_token(str(e), self.token)}", "")


# -------------------- HILO: API GITHUB --------------------
class GitHubApiWorker(QThread):
    repos_loaded = pyqtSignal(list)
    repo_created = pyqtSignal(dict)
    error_signal = pyqtSignal(str)

    def __init__(self, mode, token, payload=None):
        super().__init__()
        self.mode = mode
        self.token = token
        self.payload = payload or {}

    def headers(self):
        return {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28"
        }

    def run(self):
        try:
            if self.mode == "list":
                repos = []
                page = 1
                while True:
                    r = requests.get(
                        f"{GITHUB_API}/user/repos",
                        headers=self.headers(),
                        params={"per_page": 100, "page": page, "sort": "updated"},
                        timeout=20
                    )
                    if r.status_code != 200:
                        self.error_signal.emit(f"Error GitHub ({r.status_code}): {r.text}")
                        return
                    batch = r.json()
                    if not batch:
                        break
                    repos.extend(batch)
                    page += 1
                self.repos_loaded.emit(repos)

            elif self.mode == "create":
                r = requests.post(
                    f"{GITHUB_API}/user/repos",
                    headers=self.headers(),
                    json=self.payload,
                    timeout=20
                )
                if r.status_code not in (200, 201):
                    self.error_signal.emit(f"No se pudo crear ({r.status_code}): {r.text}")
                    return
                self.repo_created.emit(r.json())
        except Exception as e:
            self.error_signal.emit(f"Error de conexión: {e}")


# -------------------- VENTANA PRINCIPAL --------------------
class GitHubManagerApp(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("GitHub Repo Sync Pro")
        self.setMinimumSize(820, 640)
        self.repos_cache = []
        self.workers = []
        self.init_ui()
        self.apply_styles()

    def track_worker(self, w):
        self.workers.append(w)
        w.finished.connect(lambda: self.workers.remove(w) if w in self.workers else None)
        w.start()

    def init_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(14)

        title = QLabel("GITHUB REPO SYNC PRO")
        title.setObjectName("titleLabel")
        subtitle = QLabel("Explora, crea, clona, sincroniza y sube repositorios con estilo azul metalizado")
        subtitle.setObjectName("subtitleLabel")
        layout.addWidget(title)
        layout.addWidget(subtitle)

        sep = QFrame()
        sep.setFrameShape(QFrame.HLine)
        sep.setObjectName("separator")
        layout.addWidget(sep)

        auth_layout = QHBoxLayout()
        auth_label = QLabel("Token GitHub (PAT):")
        auth_label.setObjectName("sectionLabel")
        self.token_input = QLineEdit()
        self.token_input.setEchoMode(QLineEdit.Password)
        self.token_input.setPlaceholderText("ghp_... (o variable GITHUB_TOKEN)")
        env_token = os.environ.get("GITHUB_TOKEN", "")
        if env_token:
            self.token_input.setText(env_token)

        self.toggle_token_btn = QPushButton("Mostrar")
        self.toggle_token_btn.setObjectName("secondaryBtn")
        self.toggle_token_btn.clicked.connect(self.toggle_token_visibility)

        self.load_repos_btn = QPushButton("Cargar repositorios")
        self.load_repos_btn.setObjectName("primaryBtn")
        self.load_repos_btn.clicked.connect(self.load_repositories)

        auth_layout.addWidget(auth_label)
        auth_layout.addWidget(self.token_input)
        auth_layout.addWidget(self.toggle_token_btn)
        auth_layout.addWidget(self.load_repos_btn)
        layout.addLayout(auth_layout)

        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)

        self.tabs.addTab(self.build_repos_tab(), "Mis Repositorios")
        self.tabs.addTab(self.build_create_tab(), "Crear Repositorio")
        self.tabs.addTab(self.build_push_tab(), "Subir Cambios")

        log_lbl = QLabel("Registro de actividad")
        log_lbl.setObjectName("sectionLabel")
        layout.addWidget(log_lbl)

        self.log_output = QTextEdit()
        self.log_output.setReadOnly(True)
        self.log_output.setMaximumHeight(160)
        layout.addWidget(self.log_output)

    def build_repos_tab(self):
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setSpacing(10)

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Filtrar repositorios por nombre...")
        self.search_input.textChanged.connect(self.filter_repos)
        lay.addWidget(self.search_input)

        self.repo_list = QListWidget()
        self.repo_list.itemSelectionChanged.connect(self.on_repo_selected)
        lay.addWidget(self.repo_list)

        dest_lay = QHBoxLayout()
        self.clone_dest_input = QLineEdit()
        self.clone_dest_input.setPlaceholderText("Carpeta destino para bajar/clonar el repositorio...")
        browse_btn = QPushButton("Destino...")
        browse_btn.setObjectName("secondaryBtn")
        browse_btn.clicked.connect(self.select_clone_dest)
        dest_lay.addWidget(self.clone_dest_input)
        dest_lay.addWidget(browse_btn)
        lay.addLayout(dest_lay)

        actions_lay = QHBoxLayout()
        self.selected_url_label = QLabel("Ningún repositorio seleccionado")
        self.selected_url_label.setObjectName("statusBadge")
        self.clone_btn = QPushButton("⬇  Bajar / Clonar repositorio")
        self.clone_btn.setObjectName("primaryBtn")
        self.clone_btn.clicked.connect(self.clone_selected_repo)
        actions_lay.addWidget(self.selected_url_label, stretch=1)
        actions_lay.addWidget(self.clone_btn)
        lay.addLayout(actions_lay)

        return tab

    def build_create_tab(self):
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setSpacing(12)

        lay.addWidget(self.make_label("Nombre del nuevo repositorio"))
        self.new_repo_name = QLineEdit()
        self.new_repo_name.setPlaceholderText("ej: mi-nuevo-proyecto")
        lay.addWidget(self.new_repo_name)

        lay.addWidget(self.make_label("Descripción (opcional)"))
        self.new_repo_desc = QLineEdit()
        self.new_repo_desc.setPlaceholderText("Breve descripción del proyecto")
        lay.addWidget(self.new_repo_desc)

        row = QHBoxLayout()
        self.visibility_combo = QComboBox()
        self.visibility_combo.addItems(["Público", "Privado"])
        self.init_readme_chk = QCheckBox("Inicializar con README.md")
        self.init_readme_chk.setChecked(True)
        self.clone_after_create_chk = QCheckBox("Clonar automáticamente tras crear")
        self.clone_after_create_chk.setChecked(True)
        row.addWidget(self.visibility_combo)
        row.addWidget(self.init_readme_chk)
        row.addWidget(self.clone_after_create_chk)
        lay.addLayout(row)

        create_btn = QPushButton("＋  Crear repositorio en GitHub")
        create_btn.setObjectName("primaryBtn")
        create_btn.setFixedHeight(42)
        create_btn.clicked.connect(self.create_repository)
        lay.addWidget(create_btn)
        lay.addStretch()
        return tab

    def build_push_tab(self):
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setSpacing(12)

        lay.addWidget(self.make_label("Directorio local del proyecto"))
        dir_lay = QHBoxLayout()
        self.local_path_input = QLineEdit()
        self.local_path_input.setPlaceholderText("Selecciona la carpeta del repositorio...")
        self.local_path_input.textChanged.connect(self.check_local_repo)
        browse = QPushButton("Buscar...")
        browse.setObjectName("secondaryBtn")
        browse.clicked.connect(self.select_local_dir)
        dir_lay.addWidget(self.local_path_input)
        dir_lay.addWidget(browse)
        lay.addLayout(dir_lay)

        self.local_status_label = QLabel("Estado: Ningún repositorio seleccionado")
        self.local_status_label.setObjectName("statusBadge")
        lay.addWidget(self.local_status_label)

        lay.addWidget(self.make_label("Mensaje de commit"))
        self.commit_input = QLineEdit()
        self.commit_input.setPlaceholderText("Ej: Mejoras en el diseño y lógica")
        lay.addWidget(self.commit_input)

        self.auto_sync_chk = QCheckBox("Reintentar automáticamente con pull --rebase si hay 'fetch first'")
        self.auto_sync_chk.setChecked(True)
        lay.addWidget(self.auto_sync_chk)

        btn_row = QHBoxLayout()
        self.pull_btn = QPushButton("⟳  Pull / Sincronizar")
        self.pull_btn.setObjectName("secondaryBtn")
        self.pull_btn.setFixedHeight(44)
        self.pull_btn.clicked.connect(self.pull_changes)

        self.push_btn = QPushButton("⬆  Subir cambios al repositorio")
        self.push_btn.setObjectName("primaryBtn")
        self.push_btn.setFixedHeight(44)
        self.push_btn.clicked.connect(self.push_changes)

        btn_row.addWidget(self.pull_btn)
        btn_row.addWidget(self.push_btn, stretch=1)
        lay.addLayout(btn_row)
        lay.addStretch()
        return tab

    def make_label(self, text):
        lbl = QLabel(text)
        lbl.setObjectName("sectionLabel")
        return lbl

    def apply_styles(self):
        self.setStyleSheet("""
            QMainWindow, QWidget {
                background-color: #0D1117;
                color: #E6EDF3;
                font-family: "Segoe UI", "Roboto", Arial, sans-serif;
                font-size: 13px;
            }
            #titleLabel { font-size: 22px; font-weight: 700; letter-spacing: 2px; color: #58A6FF; }
            #subtitleLabel { font-size: 12px; color: #8B949E; }
            #separator {
                border: none; height: 1px;
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                    stop:0 #1F6FEB, stop:0.5 #388BFD, stop:1 #161B22);
            }
            #sectionLabel { font-weight: 600; color: #C9D1D9; }
            #statusBadge {
                color: #79C0FF; font-size: 12px; padding: 6px 10px;
                background-color: #161B22; border: 1px solid #1F3A5F; border-radius: 6px;
            }
            QLineEdit, QComboBox, QListWidget {
                background-color: #161B22; border: 1px solid #30363D;
                border-radius: 6px; padding: 8px 10px; color: #E6EDF3;
            }
            QLineEdit:focus, QComboBox:focus { border: 1px solid #388BFD; }
            QListWidget::item:selected { background-color: #1F6FEB; color: #FFFFFF; }
            QTextEdit {
                background-color: #090C10; border: 1px solid #21262D; border-radius: 6px;
                padding: 8px; color: #A5D6FF; font-family: "Consolas", monospace; font-size: 12px;
            }
            QTabWidget::pane {
                border: 1px solid #21262D; border-radius: 8px; background: #0D1117; padding: 10px;
            }
            QTabBar::tab {
                background: #161B22; color: #8B949E; padding: 9px 18px;
                border: 1px solid #21262D; border-bottom: none; border-top-left-radius: 6px; border-top-right-radius: 6px;
                margin-right: 4px;
            }
            QTabBar::tab:selected { background: #1C2636; color: #58A6FF; font-weight: 600; border-color: #388BFD; }
            #secondaryBtn {
                background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #21262D, stop:1 #161B22);
                border: 1px solid #30363D; border-radius: 6px; padding: 8px 14px; color: #C9D1D9; font-weight: 600;
            }
            #secondaryBtn:hover { border: 1px solid #58A6FF; color: #FFFFFF; }
            #primaryBtn {
                background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                    stop:0 #2F81F7, stop:0.5 #1F6FEB, stop:1 #1651B5);
                border: 1px solid #58A6FF; border-radius: 7px; color: #FFFFFF; font-weight: 700; padding: 8px 16px;
            }
            #primaryBtn:hover { background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #4493F8, stop:1 #1F6FEB); }
            #primaryBtn:disabled, #secondaryBtn:disabled { background: #161B22; border-color: #30363D; color: #484F58; }
        """)

    def log(self, msg):
        self.log_output.append(msg)

    def get_token(self):
        token = self.token_input.text().strip()
        if not token:
            QMessageBox.warning(self, "Token requerido", "Ingresa tu Personal Access Token de GitHub.")
            return None
        return token

    def toggle_token_visibility(self):
        if self.token_input.echoMode() == QLineEdit.Password:
            self.token_input.setEchoMode(QLineEdit.Normal)
            self.toggle_token_btn.setText("Ocultar")
        else:
            self.token_input.setEchoMode(QLineEdit.Password)
            self.toggle_token_btn.setText("Mostrar")

    def load_repositories(self):
        token = self.get_token()
        if not token:
            return
        self.log("▶ Consultando repositorios en GitHub...")
        worker = GitHubApiWorker("list", token)
        worker.repos_loaded.connect(self.on_repos_loaded)
        worker.error_signal.connect(self.on_api_error)
        self.track_worker(worker)

    def on_repos_loaded(self, repos):
        self.repos_cache = repos
        self.filter_repos()
        self.log(f"✔ Se cargaron {len(repos)} repositorios.")

    def filter_repos(self):
        query = self.search_input.text().strip().lower()
        self.repo_list.clear()
        for repo in self.repos_cache:
            name = repo.get("full_name", "")
            if query and query not in name.lower():
                continue
            vis = "🔒 Privado" if repo.get("private") else "🌐 Público"
            item = QListWidgetItem(f"{name}   [{vis}]")
            item.setData(Qt.UserRole, repo)
            self.repo_list.addItem(item)

    def on_repo_selected(self):
        items = self.repo_list.selectedItems()
        if not items:
            self.selected_url_label.setText("Ningún repositorio seleccionado")
            return
        repo = items[0].data(Qt.UserRole)
        self.selected_url_label.setText(repo.get("clone_url", ""))

    def select_clone_dest(self):
        folder = QFileDialog.getExistingDirectory(self, "Seleccionar carpeta destino")
        if folder:
            self.clone_dest_input.setText(folder)

    def clone_selected_repo(self):
        items = self.repo_list.selectedItems()
        if not items:
            QMessageBox.warning(self, "Selección", "Selecciona un repositorio de la lista.")
            return
        dest = self.clone_dest_input.text().strip()
        if not dest or not os.path.isdir(dest):
            QMessageBox.warning(self, "Carpeta", "Selecciona una carpeta destino válida.")
            return

        repo = items[0].data(Qt.UserRole)
        url = repo.get("clone_url")
        token = self.token_input.text().strip()
        self.clone_btn.setEnabled(False)
        worker = GitCloneWorker(url, dest, token)
        worker.log_signal.connect(self.log)
        worker.finished_signal.connect(self.on_clone_finished)
        self.track_worker(worker)

    def on_clone_finished(self, ok, msg, target_path):
        self.clone_btn.setEnabled(True)
        if ok:
            self.local_path_input.setText(target_path)
            self.log(f"✔ {msg}")
            QMessageBox.information(self, "Clonado", msg)
        else:
            self.log(f"✖ {msg}")
            QMessageBox.critical(self, "Error al clonar", msg)

    def create_repository(self):
        token = self.get_token()
        if not token:
            return
        name = self.new_repo_name.text().strip()
        if not name:
            QMessageBox.warning(self, "Nombre requerido", "Escribe un nombre para el repositorio.")
            return

        payload = {
            "name": name,
            "description": self.new_repo_desc.text().strip(),
            "private": self.visibility_combo.currentText() == "Privado",
            "auto_init": self.init_readme_chk.isChecked(),
        }
        self.log(f"▶ Creando repositorio '{name}'...")
        worker = GitHubApiWorker("create", token, payload)
        worker.repo_created.connect(self.on_repo_created)
        worker.error_signal.connect(self.on_api_error)
        self.track_worker(worker)

    def on_repo_created(self, repo):
        full_name = repo.get("full_name")
        clone_url = repo.get("clone_url")
        self.log(f"✔ Repositorio creado: {full_name}")
        QMessageBox.information(self, "Creado", f"Repositorio creado:\n{full_name}")
        self.repos_cache.insert(0, repo)
        self.filter_repos()

        if self.clone_after_create_chk.isChecked():
            dest = self.clone_dest_input.text().strip()
            if not dest:
                dest = QFileDialog.getExistingDirectory(self, "Elegir carpeta para clonar el nuevo repo")
            if dest and os.path.isdir(dest):
                self.clone_dest_input.setText(dest)
                worker = GitCloneWorker(clone_url, dest, self.token_input.text().strip())
                worker.log_signal.connect(self.log)
                worker.finished_signal.connect(self.on_clone_finished)
                self.track_worker(worker)

    def on_api_error(self, err):
        self.log(f"✖ {err}")
        QMessageBox.critical(self, "Error GitHub API", err)

    def select_local_dir(self):
        folder = QFileDialog.getExistingDirectory(self, "Seleccionar directorio local")
        if folder:
            self.local_path_input.setText(folder)

    def check_local_repo(self):
        path = self.local_path_input.text().strip()
        if not path or not os.path.isdir(path):
            self.local_status_label.setText("Estado: Ningún repositorio seleccionado")
            return
        if os.path.isdir(os.path.join(path, ".git")):
            res = subprocess.run(
                ["git", "branch", "--show-current"],
                cwd=path, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
            )
            branch = res.stdout.strip() or "desconocida"
            self.local_status_label.setText(f"Estado: Repositorio válido  |  Rama: {branch}")
        else:
            self.local_status_label.setText("Estado: No contiene carpeta .git")

    def set_sync_buttons_enabled(self, enabled):
        self.pull_btn.setEnabled(enabled)
        self.push_btn.setEnabled(enabled)

    def pull_changes(self):
        path = self.local_path_input.text().strip()
        if not path or not os.path.isdir(path):
            QMessageBox.warning(self, "Directorio", "Selecciona un repositorio local válido.")
            return
        token = self.token_input.text().strip()
        self.set_sync_buttons_enabled(False)
        worker = GitSyncWorker(path, mode="pull", token=token)
        worker.log_signal.connect(self.log)
        worker.finished_signal.connect(lambda ok, msg: self.on_sync_finished(ok, msg, clear_commit=False))
        self.track_worker(worker)

    def push_changes(self):
        path = self.local_path_input.text().strip()
        if not path or not os.path.isdir(path):
            QMessageBox.warning(self, "Directorio", "Selecciona un repositorio local válido.")
            return
        msg = self.commit_input.text().strip() or "Actualización automática"
        token = self.token_input.text().strip()
        self.set_sync_buttons_enabled(False)
        worker = GitSyncWorker(
            path,
            mode="push",
            commit_message=msg,
            token=token,
            auto_retry_fetch_first=self.auto_sync_chk.isChecked()
        )
        worker.log_signal.connect(self.log)
        worker.finished_signal.connect(lambda ok, msg: self.on_sync_finished(ok, msg, clear_commit=True))
        self.track_worker(worker)

    def on_sync_finished(self, ok, msg, clear_commit=False):
        self.set_sync_buttons_enabled(True)
        if ok:
            self.log(f"✔ {msg}")
            QMessageBox.information(self, "Éxito", msg)
            if clear_commit:
                self.commit_input.clear()
        else:
            self.log(f"✖ {msg}")
            QMessageBox.critical(self, "Error", msg)


if __name__ == "__main__":
    app = QApplication(sys.argv)
    win = GitHubManagerApp()
    win.show()
    sys.exit(app.exec_())
