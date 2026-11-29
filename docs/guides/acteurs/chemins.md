# Chemins de points

Ce guide pose un **chemin** dans la scène, une suite de points nommée que des acteurs suivent : une
ronde de garde, le trajet d'une plateforme mobile, un rail. Le chemin appartient à la scène et vit
en coordonnées monde ; plusieurs acteurs peuvent suivre le même chemin, chacun à son rythme.

**Ce qu'il vous faut :** une scène et un acteur avec un sprite et un script (composant **Script**).
Pour déplacer un acteur à la main, voir [Déplacer un acteur](deplacer-acteur.md).

## 1. Poser un chemin

Dans l'écran **Scenes**, prenez l'outil **Ajouter un chemin** dans la barre d'outils du canvas, puis
cliquez sur la scène : le clic pose l'**origine** du chemin. Le chemin apparaît dans le **Scene
Content**, sous les **Chemins**, où vous pouvez le sélectionner, le renommer et le supprimer. Donnez-lui
un nom clair, par exemple `Ronde` : c'est ce nom que le script emploiera.

Un chemin n'est pas un acteur et ne devient le parent de personne. Un acteur qui le suit n'en est
pas l'enfant : le lien est fait dans le script, pas par un glisser-déposer dans l'arbre.

## 2. Dessiner le trajet

Le chemin sélectionné, ses points apparaissent comme des poignées reliées par un tracé. Tous les
gestes passent par l'historique : **Ctrl+Z** les annule.

- **Ajouter un point** : double-cliquez sur le tracé.
- **Déplacer un point** : glissez sa poignée. Quand **Snap** est actif dans le canvas, la poignée se
  cale sur la grille de 8 pixels, en coordonnées monde (même si l'origine du chemin est hors grille).
- **Retirer un point** : double-cliquez sur sa poignée.
- **Sélectionner des points** : un clic simple sur une poignée isole le point ; **Maj** ou **Ctrl** en
  ajoutent ou en retirent ; un clic sur le tracé vise la chaîne entière. **Suppr** retire les points
  visés, ou le chemin entier si aucun point n'est visé.
- **Dupliquer** : **Ctrl+D**, ou **Alt+glisser** le chemin.
- **Copier d'une scène à l'autre** : **Ctrl+C** puis **Ctrl+V**, y compris vers une autre scène.

Un chemin accepte jusqu'à 255 points.

## 3. Régler le parcours

Sélectionnez le chemin pour ouvrir son inspecteur :

- **Origine X** et **Origine Y** : la position monde d'où partent les points.
- **Parcours** : ce que fait un suiveur arrivé au dernier point.
  - **Une fois** : il s'arrête au bout.
  - **Boucle** : il repart du premier point.
  - **Aller-retour** : il revient en sens inverse.
- **Points (coordonnées locales)** : la liste des points, éditable au pixel. Chaque point est un
  décalage par rapport à l'origine ; sa position monde est l'origine plus ce décalage. **Ajouter un
  point** en crée un à la fin.

Le mode appartient au **chemin**. La progression, elle, appartient à chaque **acteur** : deux acteurs
qui suivent le même chemin gardent chacun leur propre curseur et leur propre sens.

## 4. Suivre un chemin en script

`self:follow_path(chemin, vitesse)` avance l'acteur vers son point courant, puis fait progresser son
curseur. Récupérez le chemin par son nom avec `path:get("Nom")` :

```lua
function on_update()
    self:follow_path(path:get("Ronde"), 1)
end
```

Avec le mode **Boucle**, l'acteur fait sa ronde sans fin ; avec **Une fois**, il s'arrête au dernier
point. Le déplacement respecte les murs de la carte de collision, comme `move_and_collide`.

`follow_path` renvoie `true` sur l'image où un point est atteint. Servez-vous-en pour déclencher une
réaction à chaque étape :

```lua
function on_update()
    if self:follow_path(path:get("Ronde"), 1) then
        -- un point vient d'être atteint : marquer une pause, jouer un son...
    end
end
```

## 5. Lire les points soi-même

Pour composer un mouvement sur mesure plutôt que de laisser `follow_path` avancer, lisez les points
du chemin :

- `path:get("Nom")` : une référence au chemin, stable pendant la scène.
- `path:count()` : le nombre de points.
- `path:point(index)` : la position monde d'un point, en `vec2`. Les index commencent à **1** ; un
  index hors plage renvoie `vec2(0, 0)`.

```lua
local cible = path:point(1)
self:move_to(cible, 1)
```

## À savoir

- Le nom passé à `path:get` est **littéral** et résolu à la compilation : la scène doit posséder un
  chemin de ce nom, sinon le projet ne compile pas.
- Un chemin est de la **donnée de scène**, pas une trajectoire par images : pour un mouvement scénarisé
  (un boss qui fait son huit), voir plutôt les séquences dans le [guide de scripting](../../scripting.md).
- Les points de l'inspecteur sont en coordonnées **locales** (un décalage depuis l'origine) ; `path:point`
  et `follow_path`, eux, travaillent en coordonnées **monde**.
