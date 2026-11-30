# Poursuite et navigation

Ce guide fait **poursuivre le joueur** par des ennemis qui contournent les murs, puis montre les
variantes utiles : garder ses distances, ne réagir que si l'on voit sa cible, suivre un terrain à
coûts. Le moteur fournit les primitives (propager un coût, en tirer un chemin ou une direction) ; la
décision, elle, reste dans vos scripts.

**Ce qu'il vous faut :** une scène avec une carte de collision (des murs), un acteur `Player` que le
joueur déplace, et un ennemi (un prefab `Chaser`, par exemple) avec un composant **Script**. Pour les
bases du mouvement et des collisions, voir [Déplacer un acteur](../acteurs/deplacer-acteur.md) et
[Collisions](../acteurs/collisions.md).

Le catalogue complet des fonctions est dans le panneau **API** de l'éditeur, sections **Données**
(module `grid`) et **Gameplay** (module `navigation`), et dans la [référence de scripting](../../scripting-reference.md).

## 1. Une poursuite, une grille partagée

La façon la plus simple de poursuivre en évitant les murs tient en une grille et deux appels. L'idée :
calculer **une** carte de flux vers le joueur, que **tous** les ennemis lisent. Le coût ne dépend pas
du nombre d'ennemis.

D'abord, la grille de travail. Dans l'écran **Scenes**, créez une **grille de données** nommée `Flow`
(elle apparaît dans le **Scene Content**, sous les **Grilles de données**). Dans son inspecteur, cochez
**Partagée (RAM)** : la grille devient modifiable au runtime, et chaque script de la scène lit et écrit
la même, par `data.grid.Flow`.

Le **script de la scène** entretient le flux, par exemple toutes les 8 images :

```lua
function on_update()
    if scene.frame % 8 == 0 then
        local p = actor:get("Player")
        if p then
            navigation:flow_to(data.grid.Flow, p.position)
        end
    end
end
```

`navigation:flow_to(sortie, position)` échantillonne la collision de la scène, propage un coût depuis
la position du joueur et remplit la grille d'un champ de directions, le tout en un appel.

Chaque **ennemi** lit sa case et avance :

```lua
function on_update()
    self:move_and_collide(navigation:direction_at(data.grid.Flow, self.position) * 2)
end
```

`navigation:direction_at(flux, position)` rend un pas unitaire (un `vec2` dont chaque axe vaut -1, 0
ou 1) vers la source. Multiplié par la vitesse et passé à `self:move_and_collide`, il fait avancer
l'ennemi vers le joueur sans traverser les murs. La scène ne pilote pas les ennemis : elle tient la
carte à jour, chacun décide de son déplacement.

## 2. Sans grille : foncer ou garder ses distances

Quand il n'y a pas de mur à contourner, inutile de passer par une grille. Deux fonctions rendent
directement un déplacement, sans état :

```lua
function on_update()
    local joueur = actor:get("Player")
    -- Foncer, puis ralentir en approchant pour ne pas osciller autour de la cible :
    self:move_and_collide(navigation:approach(self.position, joueur.position, 4, 24, 2))
end
```

`navigation:approach(position, cible, rayon_arret, rayon_ralenti, vitesse_max)` rend `(0, 0)` sous le
rayon d'arrêt, puis une vitesse qui monte progressivement.

`navigation:keep_distance(position, cible, min, max, vitesse)` tient une **distance** : l'acteur se
rapproche au-delà de `max`, recule en deçà de `min`, et reste immobile dans la bande. Pratique pour un
tireur qui garde le joueur à portée sans le coller.

## 3. Ne réagir que si l'on voit le joueur

`navigation:line_of_sight(blocage, x0, y0, x1, y1)` dit si la ligne entre deux **cases** est dégagée.
La grille de blocage est une **règle de jeu** (un buisson, de la fumée), pas forcément la collision
physique : à vous de la remplir. Les coordonnées sont des cases, à partir de 1.

```lua
if navigation:line_of_sight(data.grid.Vue, ex, ey, px, py) then
    -- le joueur est en vue : passer en alerte
end
```

Pour une simple distance, pas besoin de grille : comparez `self.position` et `joueur.position` en Lua.

## 4. Un terrain à coûts, un chemin précis

Pour qu'une case « coûte » plus qu'une autre (l'eau, la boue) ou pour obtenir la **liste des pas** vers
une cible, séparez les deux temps que `flow_to` enchaîne.

1. **Peignez un terrain.** Créez une grille de données `Terrain` et peignez-y des valeurs (0, 1, 2…)
   avec l'outil de peinture de surface. Laissez-la **sans** l'option RAM si elle ne change pas en jeu :
   elle reste en lecture seule, en ROM.
2. **Propagez un coût** depuis une case, avec un tableau de coûts par type de terrain :

```lua
-- Un coût par type de terrain (sol bon marché, boue trois fois plus chère).
-- Un coût nul, négatif ou hors table est un mur. La fiche du panneau API
-- précise comment la valeur peinte indexe ce tableau.
local couts = {1, 3}

navigation:spread_from(data.grid.Cout, sx, sy, 20, data.grid.Terrain, couts)
```

`spread_from` écrit une **carte de coûts** dans une grille de travail. Ensuite, au choix :

- `navigation:path_to(cout, x, y, out)` écrit le **chemin** vers une case dans un `array` (une suite de
  directions à rejouer) et rend le nombre de pas ;
- `navigation:make_flow(cout, out)` écrit un **champ de flux** réutilisable par plusieurs agents, comme
  au point 1 mais sur votre terrain à coûts.

`navigation:cost_at` et `navigation:reachable` relisent la carte de coûts pour, par exemple, afficher
la portée d'une unité.

## À savoir

- Une **grille peinte** (`data.grid.<Nom>`) est en lecture seule (en ROM) tant que vous ne cochez pas
  **Partagée (RAM)**. Une grille RAM coûte un octet d'EWRAM par case et appartient à **sa** scène.
- `data.grid.Flow` dans le script de la scène 2 ne désigne pas la grille de la scène 1 : une grille de
  données appartient à la scène qui la porte.
- `flow_to` borne sa grille à 1024 cases (son tampon interne). Au-delà, enchaînez `spread_from` puis
  `make_flow` à la main.
- La navigation se fait sur quatre directions ; les diagonales ne sont pas prises en compte.
- Une IA est un **script**, pas un système : le moteur ne décide ni qui joue, ni quoi faire en arrivant.
  Mettez cette logique dans le script de l'acteur, dans celui de la scène, ou dans un acteur de réglage
  sans sprite.
