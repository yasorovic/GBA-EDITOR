"""
CommandDispatcher — point unique pour toutes les mutations du projet.

Règle absolue :
  - TOUT appel à save_scene/save/save_prefab passe par ici.
  - Le watcher est toujours suspendu pendant une mutation.
  - Les panels appellent get_dispatcher().xxx() pour muter.
  - window.py s'abonne via .on() aux événements du dispatcher.

Usage :
    from core.command_dispatcher import get_dispatcher
    get_dispatcher().delete_actor(actor)
    get_dispatcher().on("actors_list_changed", panel.refresh)

Événements émis :
    "scene_sprites_changed"        — recréer les sprites canvas
    "actors_list_changed"          — rafraîchir la liste actors
    "bg_slot_changed"  (int slot)  — rafraîchir un BG slot précis
    "ui_background_changed"         — un fond d'interface a changé : redessiner les zones d'interface
    "bg_layer_visibility"    (int, bool)     — visibilité viewport d'un layer BG
    "status_message"   (str msg)   — afficher dans la barre de statut
    "scripts_changed"              — rafraîchir la liste des scripts
    "ui_text_links_changed"        — un élément de mise en page a changé de
                                     `text_key` (créé ou rebranché) : l'écran
                                     Texte doit relire qui cite quoi
    "flush_script_edits"           — le Script Editor doit persister sa frappe
                                     en cours (avant réécriture de scripts)
    "palettes_changed"             — rafraîchir le catalogue de palettes
    "project_tree_changed"         — un élément a été renommé/créé, ou le lien
                                     prefab d'un actor a changé (Relink/Expose/
                                     Unlink) : repeupler les arbres du panneau
                                     projet (cf. Project._notify_renamed)
    "disk_changed"                 — un fichier est né sous `assets/` par un
                                     geste de l'éditeur (un prefab exposé ou
                                     copié) : repeupler l'onglet Disk
"""
from __future__ import annotations
from pathlib import Path
from typing import Optional, TYPE_CHECKING
from contextlib import contextmanager

import copy

from core.resources import asset_reconciliation
from core.events import EventEmitter
from core.models.scene import Actor, Area, Prefab
from core.models.waypoint_path import WaypointPath
from core.models.unique_name import copy_name, unique_name
from core.history import get_history, AddActorCmd
from core.text_table_link import TableSync
from core.selection_bus import get_bus

if TYPE_CHECKING:
    from core.models.scene import Scene
    from core.project import Project
    from core.project_watcher import ProjectWatcher


class CommandDispatcher(EventEmitter):
    """
    Dispatcher centralisé — singleton, initialiser via setup() après chaque chargement projet.
    """

    def __init__(self):
        super().__init__()
        self._project: Optional["Project"] = None
        self._watcher: Optional["ProjectWatcher"] = None

    @property
    def project(self) -> Optional["Project"]:
        return self._project

    def setup(self, project, watcher):
        """Appelé par MainWindow à chaque chargement/création de projet."""
        self._project = project
        self._watcher = watcher
        project.deleted_files.attach_watcher(watcher)
        # Le projet énonce des faits, l'application les met en mots et
        # rafraîchit les vues. C'est ce branchement-ci qui remplace l'import du
        # dispatcher que `Project` faisait autrefois : la dépendance ne va plus
        # que dans un sens, et un projet ouvert sans interface reste muet de
        # lui-même. `off` d'abord : rebrancher deux fois le même projet
        # doublerait chaque message.
        project.events.off("renamed", self._on_project_renamed)
        project.events.off("status", self._on_project_status)
        project.events.on("renamed", self._on_project_renamed)
        project.events.on("status", self._on_project_status)
        project.rename_scope = self._rename_scope
        self._table_sync = TableSync(project)
        get_history().after_execute = self._sync_linked_tables

    def _sync_linked_tables(self):
        """Une table liée suit sa séquence de textes dans la même entrée d'historique."""
        restore = self._table_sync()
        if restore is None:
            return None
        if restore.changed:
            self.notify_data_tables_changed()

        def undo():
            restore()
            if restore.changed:
                self.notify_data_tables_changed()
        return undo

    # ── Ce que le projet annonce ──────────────────────────────────

    @contextmanager
    def _rename_scope(self):
        """La portée dans laquelle `Project` déroule un renommage : frappe en
        cours persistée avant de lire les scripts sur disque, surveillant
        suspendu pendant nos propres écritures."""
        self.flush_script_edits()
        with self.suspended():
            yield

    def _on_project_status(self, msg: str):
        self._emit("status_message", msg)

    def _on_project_renamed(self, label: str, old: str, new: str,
                            refs: dict, n_texts: int, n_regions: int = 0):
        """Met en mots un renommage et rafraîchit ce qui affiche le nom."""
        msg = f"{label} renamed: “{old}” → “{new}”"
        if refs:
            n_refs = sum(refs.values())
            files  = ", ".join(sorted(p.name for p in refs))
            msg += (f" — {n_refs} reference(s) updated in "
                    f"{len(refs)} script(s): {files}")
        if n_texts:
            msg += f" — {n_texts} text(s) updated"
        if n_regions:
            msg += f" — {n_regions} UI zone(s) relinked"
        self._emit("project_tree_changed")
        if refs:
            self.notify_scripts_changed()
        # En dernier : les rafraîchissements ci-dessus peuvent poster leur
        # propre message de statut, celui du renommage doit rester visible.
        self._emit("status_message", msg)

    @contextmanager
    def suspended(self):
        """Suspend le watcher de fichiers pendant une écriture directe sur disque
        (ex. réécriture d'un PNG indexé par le Sprite Editor) — évite que le
        watcher recharge tout l'écran et réinitialise l'UI (palette de preview…).
        No-op si aucun watcher n'est branché (ex. tests headless)."""
        if self._watcher:
            with self._watcher.suspended():
                yield
        else:
            yield

    # ── Helpers ───────────────────────────────────────────────────

    # `self.suspended()` et non `self._watcher.suspended()` : sans watcher
    # (build headless, test), l'accès direct lève une AttributeError au fond
    # d'un slot Qt, donc un abandon de processus sans trace.
    def _save_scene(self):
        if not self._project or not self._project.active_scene:
            return
        with self.suspended():
            self._project.save_scene(self._project.active_scene)

    def _save_all(self):
        if not self._project:
            return
        with self.suspended():
            self._project.save()

    # ── Asset ─────────────────────────────────────────────────────

    def relink_asset_source(self, family: str, asset, path) -> str:
        """Relie `asset` à un autre fichier source (cf. `core.asset_relink`) et rafraîchit ce qui l'affiche.
        `ValueError` — l'asset inchangé — si le fichier ne convient pas."""
        from core.asset_relink import RelinkSourceCmd
        from core.history import get_history
        if not self._project:
            raise ValueError("no project is open")

        def refresh():
            self._emit("scene_sprites_changed")
            self._emit("project_tree_changed")

        # Annulable : Ctrl+Z rend l'asset et sa source d'avant. Le surveillant de fichiers reste suspendu à chaque sens.
        command = RelinkSourceCmd(self._project, family, asset, path, after=refresh)
        with self.suspended():
            get_history().push(command)
        self._emit("status_message", f"Relinked “{asset.name}” to {Path(path).name}")
        return asset.name

    # ── Actor ─────────────────────────────────────────────────────

    def add_actor(self, name: str, x: int = 0, y: int = 0, *, parent: str | None = None) -> Optional[Actor]:
        """Ajoute un acteur avec son parent avant de notifier les vues et de le sélectionner."""
        if not self._project or not self._project.active_scene:
            return None
        scene = self._project.active_scene
        actor = Actor(name=name, x=x, y=y, parent=parent)

        def persist():
            self._save_scene()
            self._emit("actors_list_changed")
            self._emit("scene_sprites_changed")

        get_history().push(AddActorCmd(scene, actor, persist_fn=persist))
        get_bus().select(actor)
        self._emit("status_message", f"Actor created: {name}")
        return actor

    def status(self, msg: str):
        """Affiche un message dans la barre de statut.

        Exposé parce que des écrans en émettent aussi (une zone de texte créée
        au canvas, par exemple) : sans ce point d'entrée, ils appelleraient
        `_emit` depuis l'extérieur du dispatcher."""
        self._emit("status_message", msg)

    def delete_actor(self, actor: Actor):
        """Supprime un actor de la scène active (avec historique)."""
        self.delete_actors([actor])

    def delete_actors(self, actors: list):
        """Supprime un LOT d'actors de la scène active en UNE entrée
        d'historique — supprimer une sélection est un seul geste, l'annuler
        doit l'être aussi (même règle que `duplicate_actors`).

        Supprimer un parent supprime tout son SOUS-ARBRE : ses acteurs enfants (`Actor.parent`, à tout niveau) et les Areas qui
        suivent l'un d'eux. Sans cela ils gardaient un parent introuvable, que le build refuse."""
        from core.history import MacroCmd, RefreshAfterCmd, RemoveListItemsCmd
        from core.models.scene import actor_descendant_names, area_descendants
        if not self._project or not self._project.active_scene:
            return
        scene = self._project.active_scene
        picked = [a for a in actors if any(x is a for x in scene.actors)]
        if not picked:
            return
        names = {a.name for a in picked}
        for a in picked:
            names |= actor_descendant_names(scene.actors, a.name)
        victims = [a for a in scene.actors if a.name in names]
        followers = area_descendants(scene.areas, names)

        def persist():
            get_bus().clear()
            self._save_scene()
            self._emit("actors_list_changed")
            self._emit("scene_sprites_changed")

        n, m = len(victims), len(followers)
        label = f"Deleted {n} actor{'s' if n > 1 else ''}" + (f" and {m} area{'s' if m > 1 else ''}" if m else "")
        cmds = [RemoveListItemsCmd(scene.actors, victims, label=label)]
        if followers:
            cmds.append(RemoveListItemsCmd(scene.areas, followers, label=label))
        get_history().push(RefreshAfterCmd(MacroCmd(cmds, label), persist))
        self._emit("status_message", f"Deleted actor: {victims[0].name}" if n == 1 and not m else label)

    def duplicate_actor(self, actor: Actor, dx: int = 8, dy: int = 8) -> Optional[Actor]:
        """Duplique un actor (copie profonde des composants) dans la scène active,
        décalé de (dx, dy) et renommé de façon unique. Undoable."""
        new = self.duplicate_actors([actor], dx, dy)
        return new[0] if new else None

    def duplicate_actors(self, actors: list, dx: int = 8, dy: int = 8) -> list:
        """Duplique un LOT d'actors de la scène active en UNE entrée d'historique.

        Les sources doivent appartenir à la scène — c'est ce qui distingue le
        dupliquer du coller, dont les sources viennent du presse-papier (et
        peut-être d'une autre scène)."""
        if not self._project or not self._project.active_scene:
            return []
        scene = self._project.active_scene
        sources = [a for a in actors if any(x is a for x in scene.actors)]
        return self._add_actor_copies(sources, dx, dy, "Duplicated")

    def duplicate_scene_members(self, actors: list, areas: list, dx: int, dy: int) -> tuple[list, list]:
        """Duplique les acteurs et Areas sélectionnés dans une seule entrée d'historique."""
        from core.history import AddListItemsCmd, MacroCmd, RefreshAfterCmd
        if not self._project or not self._project.active_scene:
            return [], []
        scene = self._project.active_scene
        actors = [a for a in actors if any(a is item for item in scene.actors)]
        areas = [a for a in areas if any(a is item for item in scene.areas)]
        if not actors or not areas:
            return self._add_actor_copies(actors, dx, dy, "Duplicated"), self._add_area_copies(areas, dx, dy, "Duplicated")

        actor_copies = self._make_actor_copies(scene, actors, dx, dy)
        area_copies = self._make_area_copies(scene, areas, dx, dy)
        renamed = {actor.name: clone.name for actor, clone in zip(actors, actor_copies)}
        for area in area_copies:
            area.parent = renamed.get(area.parent, area.parent)

        label = f"Duplicated {len(actor_copies) + len(area_copies)} elements"
        cmds = [AddListItemsCmd(scene.actors, actor_copies), AddListItemsCmd(scene.areas, area_copies)]
        get_history().push(RefreshAfterCmd(MacroCmd(cmds, label), self.persist_areas))
        return actor_copies, area_copies

    def paste_actors(self, actors: list, dx: int = 0, dy: int = 0) -> list:
        """Colle des actors venus du presse-papier du canvas dans la scène active.

        Mêmes copies et même unicité de nom que `duplicate_actors` ; seule
        l'appartenance à la scène n'est pas exigée, la source ayant pu être
        copiée ailleurs (voire supprimée depuis)."""
        return self._add_actor_copies(list(actors), dx, dy, "Pasted")

    def _add_actor_copies(self, sources: list, dx: int, dy: int, verb: str) -> list:
        """Cœur commun du dupliquer / coller : copie profonde, nom unique,
        position résolue puis décalée, et UNE commande d'historique pour le lot."""
        from core.history import AddListItemsCmd
        if not self._project or not self._project.active_scene or not sources:
            return []
        scene = self._project.active_scene
        copies = self._make_actor_copies(scene, sources, dx, dy)

        def persist():
            self._save_scene()
            self._emit("actors_list_changed")
            self._emit("scene_sprites_changed")

        n = len(copies)
        get_history().push(AddListItemsCmd(
            scene.actors, copies, persist_fn=persist,
            label=f"{verb} {n} actor{'s' if n > 1 else ''}"))
        get_bus().select(copies[0])
        self._emit("status_message",
                   f"{verb} actor: {copies[0].name}" if n == 1
                   else f"{verb} {n} actors")
        return copies

    def _make_actor_copies(self, scene, sources: list, dx: int, dy: int) -> list[Actor]:
        # La position peut être un littéral px/tile ou une réf de variable :
        # on la résout en pixels avant d'appliquer le décalage (la copie devient
        # un placement littéral distinct).
        from core.models.field_value import (FieldValue, make_resolver,
                                             var_names_from_project)
        r = make_resolver(self._project)
        _vn = var_names_from_project(self._project)
        taken = {a.name for a in scene.actors}
        copies: list[Actor] = []
        for src in sources:
            new = copy.deepcopy(src)
            new.name = copy_name(src.name, taken)
            taken.add(new.name)
            new.x = FieldValue.parse(src.x, _vn).px(r) + dx
            new.y = FieldValue.parse(src.y, _vn).px(r) + dy
            copies.append(new)
        # Les `parent` sont des NOMS : une copie dont le parent est du lot suit la copie de ce parent (sinon le
        # sous-arbre copié resterait accroché à l'original) ; un parent resté en place est gardé ; un parent absent de
        # la scène (collé ailleurs) devient racine plutôt que de pendre dans le vide.
        renamed = {src.name: new.name for src, new in zip(sources, copies)}
        kept = {a.name for a in scene.actors}
        for new in copies:
            if new.parent in renamed:
                new.parent = renamed[new.parent]
            elif new.parent and new.parent not in kept:
                new.parent = None
        return copies

    def instantiate_prefab(self, prefab_name: str, x: int, y: int) -> Optional[Actor]:
        """Instancie un prefab dans la scène active aux coordonnées données."""
        if not self._project or not self._project.active_scene:
            return None
        prefab = self._project.get_prefab(prefab_name)
        if not prefab:
            return None
        existing = {a.name for a in self._project.active_scene.actors}
        name = unique_name(prefab.name, existing)
        actor = self._project.instantiate_actor_from_prefab(prefab, name, x=x, y=y)
        self._project.active_scene.actors.append(actor)
        self._save_scene()
        self._emit("actors_list_changed")
        self._emit("scene_sprites_changed")
        get_bus().select(actor)
        return actor

    # ── Area ──────────────────────────────────────────────────────
    # Mêmes événements que les acteurs : l'arbre de scène se rafraîchit sur `actors_list_changed`, le canvas se
    # recrée sur `scene_sprites_changed`. Une Area n'a pas d'événement à elle tant qu'elle n'a pas d'autre lecteur.

    def add_area(self, x: int = 0, y: int = 0) -> Optional[Area]:
        """Ajoute une Area neuve (forme capteur 32×32) à la scène active, centrée sur (x, y) (avec historique)."""
        from core.history import AddListItemsCmd
        from core.models.scene import AREA_DEFAULT_SIZE
        if not self._project or not self._project.active_scene:
            return None
        scene = self._project.active_scene
        area = Area(name=unique_name("Area", {a.name for a in scene.areas}),
                    x=x - AREA_DEFAULT_SIZE // 2, y=y - AREA_DEFAULT_SIZE // 2)
        get_history().push(AddListItemsCmd(scene.areas, [area], persist_fn=self.persist_areas,
                                           label=f"Created area {area.name}"))
        get_bus().select(area)
        self._emit("status_message", f"Area created: {area.name}")
        return area

    def rename_area(self, area: Area, new_name: str) -> bool:
        """Renomme une Area (annulable), scripts compris : le nom est la clé de `area:get("…")`. Rend False, sans rien
        changer, pour un nom vide, inchangé ou déjà pris dans la scène."""
        from core.history import RenameAreaCmd
        scene = self._project.active_scene if self._project else None
        new_name = new_name.strip()
        if (scene is None or not new_name or new_name == area.name
                or any(a is not area and a.name == new_name for a in scene.areas)):
            return False
        get_history().push(RenameAreaCmd(self._project, scene, area, new_name, refresh_fn=self._refresh_areas))
        return True

    def _refresh_areas(self):
        """Après un renommage (dans les deux sens) : `Project.rename_area` a déjà sauvé la scène."""
        self._emit("actors_list_changed")
        self._emit("scene_sprites_changed")

    def set_area_parent(self, area: Area, parent: Optional[str]) -> bool:
        """Fait suivre `parent` (un acteur posé de la scène) à l'Area, ou la libère (`None`). Annulable. La position MONDE ne
        change pas : seul le repère dans lequel le build l'exprime change. Rend False si rien ne change ou si `parent` n'est pas un
        acteur de la scène."""
        from core.history import SetFieldCmd
        scene = self._project.active_scene if self._project else None
        if scene is None or area.parent == parent or (parent and parent not in {a.name for a in scene.actors}):
            return False
        get_history().push(SetFieldCmd(area, "parent", area.parent, parent, label=f"{area.name}.parent",
                                       persist_fn=self.persist_areas))
        return True

    def delete_areas(self, areas: list):
        """Supprime un LOT d'Areas de la scène active en UNE entrée d'historique."""
        from core.history import RemoveListItemsCmd
        if not self._project or not self._project.active_scene:
            return
        scene = self._project.active_scene
        victims = [a for a in areas if any(x is a for x in scene.areas)]
        if not victims:
            return

        def persist():
            get_bus().clear()
            self.persist_areas()

        n = len(victims)
        get_history().push(RemoveListItemsCmd(
            scene.areas, victims, persist_fn=persist,
            label=f"Deleted {n} area{'s' if n > 1 else ''}"))
        self._emit("status_message",
                   f"Deleted area: {victims[0].name}" if n == 1 else f"Deleted {n} areas")

    def duplicate_areas(self, areas: list, dx: int = 8, dy: int = 8) -> list:
        """Duplique un LOT d'Areas de la scène active. Les sources doivent appartenir à la scène (ce qui
        distingue le dupliquer du coller, dont les sources viennent du presse-papier, d'une autre scène peut-être)."""
        if not self._project or not self._project.active_scene:
            return []
        scene = self._project.active_scene
        return self._add_area_copies([a for a in areas if any(x is a for x in scene.areas)], dx, dy, "Duplicated")

    def paste_areas(self, areas: list, dx: int = 0, dy: int = 0) -> list:
        """Colle des Areas venues du presse-papier du canvas dans la scène active (copiées ailleurs, peut-être
        dans une autre scène, peut-être supprimées depuis). C'est ce qui réutilise une Area d'une scène à l'autre."""
        return self._add_area_copies(list(areas), dx, dy, "Pasted")

    def _add_area_copies(self, sources: list, dx: int, dy: int, verb: str) -> list:
        from core.history import AddListItemsCmd
        if not self._project or not self._project.active_scene or not sources:
            return []
        scene = self._project.active_scene
        copies = self._make_area_copies(scene, sources, dx, dy)
        n = len(copies)
        get_history().push(AddListItemsCmd(scene.areas, copies, persist_fn=self.persist_areas,
                                           label=f"{verb} {n} area{'s' if n > 1 else ''}"))
        get_bus().select(copies[0])
        self._emit("status_message", f"{verb} area: {copies[0].name}" if n == 1 else f"{verb} {n} areas")
        return copies

    @staticmethod
    def _make_area_copies(scene, sources: list, dx: int, dy: int) -> list[Area]:
        taken = {a.name for a in scene.areas}
        actors = {a.name for a in scene.actors}
        copies: list[Area] = []
        for src in sources:
            new = copy.deepcopy(src)
            new.id = ""                          # l'id appartient à la scène : `assign_member_ids` en donne un neuf
            if new.parent not in actors:
                new.parent = None                # collée dans une scène sans ce parent : libre, plutôt que pendante
            new.name = copy_name(src.name, taken)
            taken.add(new.name)
            new.x, new.y = src.x + dx, src.y + dy
            copies.append(new)
        return copies

    def persist_areas(self):
        self._save_scene()
        self._emit("actors_list_changed")
        self._emit("scene_sprites_changed")

    # -- Paths -------------------------------------------------------
    # Un Path est un membre de scene, comme une Area, mais sans composants : il
    # porte uniquement une origine et des points lus par le runtime.

    def add_path(self, x: int = 120, y: int = 80) -> Optional[WaypointPath]:
        from core.history import AddListItemsCmd
        if not self._project or not self._project.active_scene:
            return None
        scene = self._project.active_scene
        path = WaypointPath(name=unique_name("Path", {p.name for p in scene.paths}), x=x, y=y)
        get_history().push(AddListItemsCmd(scene.paths, [path], persist_fn=self.persist_paths,
                                           label=f"Created path {path.name}"))
        get_bus().select(path)
        self._emit("status_message", f"Path created: {path.name}")
        return path

    def rename_path(self, path: WaypointPath, new_name: str) -> bool:
        from core.history import SetFieldCmd
        scene = self._project.active_scene if self._project else None
        new_name = new_name.strip()
        if (scene is None or not new_name or new_name == path.name
                or any(other is not path and other.name == new_name for other in scene.paths)):
            return False
        get_history().push(SetFieldCmd(path, "name", path.name, new_name, label=f"Rename path {path.name}",
                                       persist_fn=self.persist_paths))
        return True

    def delete_paths(self, paths: list):
        from core.history import RemoveListItemsCmd
        if not self._project or not self._project.active_scene:
            return
        scene = self._project.active_scene
        victims = [path for path in paths if any(item is path for item in scene.paths)]
        if not victims:
            return

        def persist():
            get_bus().clear()
            self.persist_paths()

        get_history().push(RemoveListItemsCmd(scene.paths, victims, persist_fn=persist,
                                               label=f"Deleted {len(victims)} path(s)"))

    def duplicate_paths(self, paths: list, dx: int = 8, dy: int = 8) -> list:
        """Duplique des chemins de la scène active. La source DOIT lui
        appartenir (geste Ctrl+D / Alt+glisser sur une sélection vivante)."""
        return self._add_path_copies(paths, dx, dy, "Duplicated", require_member=True)

    def paste_paths(self, paths: list, dx: int = 0, dy: int = 0) -> list:
        """Colle des chemins venus du presse-papier dans la scène active.

        Comme pour les actors, l'appartenance à la scène n'est pas exigée :
        la source a pu être copiée dans une AUTRE scène (voire supprimée)."""
        return self._add_path_copies(paths, dx, dy, "Pasted", require_member=False)

    def _add_path_copies(self, sources: list, dx: int, dy: int, verb: str,
                         require_member: bool) -> list:
        from core.history import AddListItemsCmd
        scene = self._project.active_scene if self._project else None
        if scene is None:
            return []
        taken = {path.name for path in scene.paths}
        copies = []
        for path in sources:
            if require_member and not any(item is path for item in scene.paths):
                continue
            duplicate = copy.deepcopy(path)
            duplicate.id = ""
            duplicate.name = unique_name(path.name, taken)
            taken.add(duplicate.name)
            duplicate.x += dx
            duplicate.y += dy
            copies.append(duplicate)
        if copies:
            get_history().push(AddListItemsCmd(scene.paths, copies, persist_fn=self.persist_paths,
                                               label=f"{verb} {len(copies)} path(s)"))
        return copies

    def persist_paths(self):
        self._save_scene()
        self._emit("actors_list_changed")
        self._emit("scene_sprites_changed")

    # ── Scene ─────────────────────────────────────────────────────

    def notify_project_tree_changed(self):
        """Une scène ou un prefab est né, ou a disparu : les vues qui en dérivent (Scene library, graphe des scènes)
        l'apprennent tout de suite, pas au prochain aller-retour d'écran."""
        self._emit("project_tree_changed")

    # ── Camera ────────────────────────────────────────────────────

    def add_camera(self, name: Optional[str] = None) -> Optional["Camera"]:
        """Ajoute une caméra à la scène active (avec historique). Nom unique
        dans la scène (cf. models/camera.py)."""
        from core.history import AddListItemCmd
        from core.models.camera import Camera
        from core.selection_bus import CameraSelection
        if not self._project or not self._project.active_scene:
            return None
        scene = self._project.active_scene
        cam = Camera(name=unique_name(name or "Camera", {c.name for c in scene.cameras}))

        def persist():
            self._save_scene()
            self._emit("cameras_list_changed")

        get_history().push(AddListItemCmd(scene.cameras, cam, persist_fn=persist,
                                          label=f"Add camera {cam.name}"))
        get_bus().select(CameraSelection(scene, cam))
        self._emit("status_message", f"Camera created: {cam.name}")
        return cam

    def delete_camera(self, camera):
        """Supprime une caméra de la scène active (avec historique)."""
        from core.history import RemoveListItemsCmd
        from core.selection_bus import CameraSelection
        if not self._project or not self._project.active_scene:
            return
        scene = self._project.active_scene
        if not any(c is camera for c in scene.cameras):
            return

        def persist():
            get_bus().clear()
            self._save_scene()
            self._emit("cameras_list_changed")

        get_history().push(RemoveListItemsCmd(
            scene.cameras, [camera], persist_fn=persist,
            label=f"Deleted camera {camera.name}"))
        self._emit("status_message", f"Deleted camera: {camera.name}")

    # ── Prefab ────────────────────────────────────────────────────

    # ── Sprite ────────────────────────────────────────────────────

    def save_sprite(self, sprite) -> None:
        """
        Persiste un SpriteAsset et notifie les canvas scène ouverts —
        sinon un acteur affiché dans le Scene Manager continue de montrer
        les anciennes frames après une édition dans le Sprite Editor.
        """
        if not self._project:
            return
        with self._watcher.suspended():
            self._project.save_sprite(sprite)
        self._emit("scene_sprites_changed")

    def rename_sprite(self, sprite, new_name: str) -> None:
        """Renomme un SpriteAsset (PNG + sidecar) et répare les SpriteComponent
        qui le référencent par nom, sur tous les Actors (scènes) et Prefabs —
        cf. Project.rename_sprite. Notifie les canvas scène ouverts."""
        if not self._project:
            return
        with self._watcher.suspended():
            self._project.rename_sprite(sprite, new_name)
        self._emit("scene_sprites_changed")

    # ── Palette ───────────────────────────────────────────────────

    def save_palette(self, bank) -> None:
        """Persiste une PaletteBank (l'ajoute au catalogue si nouvelle) et
        notifie les écrans affichant le catalogue — ex. une palette extraite
        depuis le Sprite Editor doit apparaître dans le Palette Library sans
        recharger le projet."""
        if not self._project:
            return
        if self._project.palettes.get(bank.name) is None:
            self._project.palettes.append(bank)
        with self._watcher.suspended():
            self._project.palettes.save(bank)
        self._refresh_background_palettes(bank.name)
        self._emit("palettes_changed")

    def _refresh_background_palettes(self, name: str) -> None:
        """Une banque du catalogue vient d'être éditée : les fonds qui la CITENT (palettes ajoutées, overrides) en
        reprennent les couleurs — ce sont des références, pas des copies. Leur cache (`palettes`) est recomposé, le fond
        est réécrit, et les canvas de scène qui l'affichent se rafraîchissent."""
        from core.resources.asset_reconciliation import catalogue_lookup
        lookup = catalogue_lookup(self._project)
        for ba in self._project.backgrounds:
            if name in ba.added_palettes or name in ba.palette_overrides.values():
                ba.resolve_palettes(lookup, ba.added_palette_colors())
                with self.suspended():
                    self._project.save_background(ba)
                self.notify_background_changed(ba)

    # ── Background ────────────────────────────────────────────────

    def notify_background_changed(self, ba) -> None:
        """Émet bg_slot_changed pour chaque layer de la scène active référençant
        ce BackgroundAsset — pour que le Scene Manager rafraîchisse son canvas
        immédiatement après une mutation depuis le Background Editor (palette,
        inpainting, recompression). N'affecte pas la sauvegarde elle-même."""
        if not self._project or not self._project.active_scene:
            return
        if ba.is_ui:
            self._emit("ui_background_changed")      # un cadre ou un fond de zone : les zones d'interface le redessinent
        for layer in self._project.active_scene.background_layers:
            if layer.background_name == ba.name:
                self._emit("bg_slot_changed", layer.bg_slot)

    # ── Sprite ────────────────────────────────────────────────────

    # ── Prefab à surcharges d'instance ────────────────────────────

    def save_prefab(self, prefab: Prefab):
        """Sauvegarde le prefab seul, puis résout ses instances en mémoire."""
        if not self._project:
            return
        with self._watcher.suspended():
            self._project.save_prefab(prefab)

        from core.models.scene import resolve_actor_prefab
        changed = False
        for scene in self._project.scenes:
            for actor in scene.actors:
                if (actor.prefab_name == prefab.name
                        and getattr(actor, "_prefab_override_format", False)):
                    resolve_actor_prefab(actor, prefab)
                    changed = True
        if changed:
            self._emit("scene_sprites_changed")
            self._emit("actors_list_changed")
        self._emit("status_message", f"Prefab '{prefab.name}' saved")

    def relink_actor_to_prefab(self, actor: Actor) -> bool:
        """« Relink to prefab » : recharge `actor` depuis son prefab —
        composants, palette et notes reviennent à l'état du template
        (« remettre les valeurs par défaut »). La réservation affine suit dans
        les composants : elle vit sur le SpriteComponent. La POSE
        (x/y/parent/priorité/...) reste celle de l'instance :
        elle n'a jamais appartenu au prefab (cf. core/models/scene.Prefab)."""
        if not self._project or not actor.prefab_name:
            return False
        prefab = self._project.get_prefab(actor.prefab_name)
        if not prefab:
            return False
        from core.models.scene import resolve_actor_prefab
        actor.prefab_overrides = {}
        actor._prefab_override_format = True
        resolve_actor_prefab(actor, prefab)
        self._save_scene()
        self._emit("scene_sprites_changed")
        self._emit("actors_list_changed")
        # Le Scene library (SceneLibraryPanel) et l'arbre de scène montrent
        # tous deux cet acteur comme instance d'un prefab (icône, badge) —
        # une action lancée depuis ce même badge doit les tenir à jour.
        self._emit("project_tree_changed")
        self._emit("status_message", f"{actor.name} relinked to '{prefab.name}'")
        return True

    def expose_actor_to_prefab(self, actor: Actor) -> bool:
        """« Expose to prefab » : pousse les composants/palette/notes de CETTE
        instance vers son prefab — l'inverse de Relink (la réservation affine
        voyage avec le SpriteComponent).
        Passe par `save_prefab()`, qui persiste ET propage à toutes les
        autres instances liées (même comportement qu'éditer le prefab
        directement — Expose ne fait qu'y injecter l'état de l'instance
        d'abord)."""
        if not self._project or not actor.prefab_name:
            return False
        prefab = self._project.get_prefab(actor.prefab_name)
        if not prefab:
            return False
        prefab.actor.components = copy.deepcopy(actor.components)
        prefab.actor.pal_bank = actor.pal_bank
        prefab.actor.is_player = actor.is_player
        prefab.actor.notes = actor.notes
        actor.prefab_overrides = {}
        actor._prefab_override_format = True
        self.save_prefab(prefab)
        # cf. relink_actor_to_prefab — même badge, même besoin de tenir à
        # jour la Scene library et l'arbre de scène.
        self._emit("project_tree_changed")
        return True

    def export_actor_to_folder(self, actor: Actor, folder: Path) -> Optional[Prefab]:
        """Canvas → onglet Disk : l'acteur devient un prefab rangé dans `folder`. Un acteur ordinaire est exposé
        (`create_prefab_from_actor`) ; l'instance d'un prefab existant en fait une COPIE de ce prefab, sous un
        nom libre — le prefab d'origine et ses instances ne bougent pas."""
        if not self._project:
            return None
        source = self._project.get_prefab(actor.prefab_name) if actor.prefab_name else None
        if source is None:
            return self.create_prefab_from_actor(actor, folder)
        duplicate = copy.deepcopy(source)           # son id, copié, est remplacé à l'enregistrement
        duplicate.name = copy_name(source.name, {pf.name for pf in self._project.prefabs})
        duplicate.actor.name = duplicate.name
        self._project.prefabs.append(duplicate)
        with self._watcher.suspended():
            self._project.prefabs.save(duplicate, folder)
        self._emit("project_tree_changed")
        self._emit("disk_changed")
        self._emit("status_message", f"Prefab '{source.name}' copied: '{duplicate.name}'")
        return duplicate

    def create_prefab_from_actor(self, actor: Actor, folder: Optional[Path] = None) -> Optional[Prefab]:
        """« Expose to prefab » depuis un acteur QUI N'EST PAS déjà une
        instance : crée un nouveau Prefab à partir de son état actuel
        (composants/palette/réservation affine/notes — la POSE ne fait
        jamais partie d'un prefab, cf. core/models/scene.Prefab) et fait de
        cet acteur sa première instance liée."""
        if not self._project:
            return None
        existing = {pf.name for pf in self._project.prefabs}
        name = unique_name(actor.name, existing)
        new_actor = copy.deepcopy(actor)
        new_actor.name = name
        prefab = Prefab(name=name, actor=new_actor)
        self._project.prefabs.append(prefab)
        with self._watcher.suspended():
            self._project.prefabs.save(prefab, folder)
        actor.prefab_name = name
        self._save_scene()
        self._emit("actors_list_changed")
        # Nouveau prefab : la Scene library doit le lister sans qu'il faille
        # rouvrir le projet.
        self._emit("project_tree_changed")
        self._emit("disk_changed")
        self._emit("status_message", f"Prefab created from {actor.name}: '{name}'")
        return prefab

    # ── Saves ─────────────────────────────────────────────────────

    def save_scene(self):
        """Sauvegarde la scène active (après drag actor, déplacement caméra)."""
        self._save_scene()

    def save_all(self):
        """Sauvegarde globale différée (après changements inspector)."""
        self._save_all()

    def save_ui_layouts(self):
        """Écrit les seules mises en page d'interface (geste de canvas sur une zone) :
        `save_all` relit et recompare les quatorze collections du projet à chaque relâchement."""
        if not self._project:
            return
        with self.suspended():
            self._project.ui_layouts.save_all()

    def notify_disk_changed(self):
        """Un fichier ou un dossier est né sous `assets/` par un geste de l'éditeur : repeupler l'onglet Disk."""
        self._emit("disk_changed")

    def notify_scripts_changed(self):
        """Notifie que la liste des scripts a changé (création, suppression)."""
        self._emit("scripts_changed")

    def notify_ui_text_links_changed(self):
        """Notifie qu'un élément de mise en page vient de changer de
        `text_key` — l'écran Texte cache qui cite quoi (`text_usage_index`) et
        doit l'oublier, sous peine d'afficher « unused » sur une entrée qu'on
        vient pourtant de brancher."""
        self._emit("ui_text_links_changed")

    def notify_texts_changed(self):
        """Rafraîchit les autres écrans qui projettent les textes."""
        self._emit("texts_changed")

    def notify_data_tables_changed(self):
        """Une table créée/mise à jour hors de l'écran Données."""
        self._emit("data_tables_changed")
        self._emit("disk_changed")
        self._emit("ui_text_links_changed")

    def flush_script_edits(self):
        """Demande au Script Editor de persister sa frappe en cours.

        Émis AVANT toute réécriture de scripts sur disque (renommage) : sans ça
        la réécriture part de la version disque, ignore les lignes non sauvées,
        et l'éditeur se retrouve avec un buffer en conflit dont la sauvegarde
        rétablirait l'ancien nom — le lien serait cassé en silence."""
        self._emit("flush_script_edits")


_dispatcher = CommandDispatcher()


def get_dispatcher() -> CommandDispatcher:
    return _dispatcher
