# Référence de scripting

Cette référence complète le [guide de scripting](scripting.md). Utilisez-la lorsque vous voulez vérifier une écriture, plutôt que de la lire avant votre premier script.

Le catalogue exhaustif des fonctions du moteur (arguments, exemples) est tenu à jour dans le panneau **API** de l'éditeur, pas ici — cette page explique ce qui ne se lit pas d'un coup d'œil sur une fiche de fonction : la grammaire du langage, les pièges, les cas qui traversent plusieurs fonctions. Elle suit les **huit mêmes sections** que la barre latérale du panneau **API**, dans le même ordre, pour qu'apprendre par l'une n'oblige pas à réapprendre par l'autre.

## Signaux

Un signal annonce un fait de jeu aux scripts de la scène, sans imposer un ordre d'appel direct. Il est reçu à l'image suivante, avant `on_update`.

```lua
function on_interact(who)
    signal:emit("lever_pulled", self, 2)
end

function on_signal_lever_pulled(emitter, value)
    if value == 2 then
        self:play_anim("open")
    end
end
```

Les noms utilisent les minuscules et `_`. La file est locale à la scène, limitée à 16 signaux par image et vidée à la transition. `signal:emit` renvoie `false` si elle est pleine. Un Behavior reste appelé explicitement par son script propriétaire.

## Le langage

Un script contient des variables, des événements proposés dans le panneau **Events**, des séquences `on_sequence_<nom>` et des fonctions privées déclarées au premier niveau.

| Valeur | Écriture | Notes |
| --- | --- | --- |
| Entier | `12`, `-3` | Seul type numérique, sur 32 bits (de -2147483648 à 2147483647). `7 / 2` vaut `3`. |
| Booléen | `true`, `false` | Utilisable comme 1 ou 0. |
| `nil` | `nil` | Vaut 0. |
| Vecteur | `vec2(x, y)`, `vec3(x, y, z)` | `+`, `-`, multiplication par un entier. |
| Rectangle | `rect(x, y, w, h)` | Pour les bornes et zones. |
| Tableau | `{1, 2, 4}` ou `array(20, 12)` | Taille fixe, entiers, indexation à partir de 1. |
| Grille | `grid(30, 20, 16)` | Tableau 2D d'un octet par case, avec un pas en pixels. Voir **Données**. |
| Chaîne | `"walk"`, `"Arena"` | Nom d'une ressource. Un littéral est aussi accepté par `text.draw`. |

**La vérité, ce n'est pas celle du vrai Lua.** En vrai Lua, seuls `nil` et `false` sont faux dans un `if` — `0` y est VRAI. Ici, `0` est FAUX, comme en C, comme partout ailleurs dans ce moteur entièrement entier : `if not hp then` fonctionne comme on l'attend d'un `hp` qui peut valoir 0, sans avoir à écrire `if hp == 0 then`. Décision volontaire, assumée — pas un oubli.

```lua
+  -  *  /  %              -- arithmétique entière
== ~= < <= > >=           -- comparaison
and or not                -- logique
&  |  ~  <<  >>  ~a         -- bit à bit : et, ou, xor, décalages, non (entiers 32 bits)
#t                         -- taille d'un tableau, connue au build
#data.table.Objets         -- nombre de lignes d'une table de données, connu au build aussi
```

Quelques règles sur les nombres, qui découlent du fait que le moteur n'a que des entiers :

- **Un littéral à virgule est tronqué vers zéro** (`1.5` vaut `1`, `-1.5` vaut `-1`), et le build avertit. Pour une fraction, mettez à l'échelle : une vitesse s'exprime en sous-pixels, `256` valant 1 pixel par frame.
- **Un littéral hors de 32 bits est une erreur** (`99999999999`).
- **`%` suit le C, pas Lua.** Le reste a le signe du dividende : `-5 % 3` vaut `-2`, là où Lua donne `1`.
- **Diviser par zéro ne plante pas la console, mais le résultat n'a aucun sens.** La division est une fonction de la bibliothèque du compilateur : avec un diviseur nul elle rend le plus grand entier pour un dividende positif, le plus petit pour un négatif, et `0` pour `0 / 0`. Le build refuse un `/ 0` ou un `% 0` écrit en clair. Un diviseur calculé n'est pas vérifié : testez-le avant de diviser.

Les opérateurs bit à bit servent à cumuler plusieurs drapeaux dans un seul entier :

```lua
flags = flags | 2                 -- activer le drapeau 2
flags = flags & ~4                -- désactiver le drapeau 4
if flags & 1 ~= 0 then            -- tester le drapeau 1
    -- Actions quand le drapeau 1 est actif
end
```

Ils portent sur des entiers de **32 bits**, la largeur d'un registre de la GBA — pas les 64 bits de Lua 5.3. Les règles qui en découlent :

- **Un décalage s'écrit entre 0 et 31.** Un compte littéral hors de cet intervalle est refusé au build. Un compte calculé qui sort de l'intervalle donne `0`.
- **`>>` est logique**, comme en Lua : les bits qui entrent à gauche sont des `0`, même pour un nombre négatif. `-1 >> 28` vaut `15`.
- **`<<` peut atteindre le bit 31**, qui est le bit de signe : `1 << 31` vaut `-2147483648`.
- **La largeur d'un drapeau est celle de la variable qui le porte.** Une globale `u8` ne garde que 8 drapeaux, une `u16` en garde 16.
- `~` seul est le « non » binaire, et `~=` reste « différent de ». Ces opérateurs ne s'appliquent ni à un `vec2`, ni à un `vec3`, ni à un `rect`.

Les boucles disponibles sont `while` et `for`. Un `for` accepte un début, une fin et un pas écrit en clair. `break` et `return` sont disponibles.

Une fonction privée prend et rend des entiers. `self` est fourni automatiquement dans un script d'acteur. Elle ne peut pas être récursive, directement ou indirectement, ni être placée dans une variable.

```lua
function degats_critiques(degats)
    return degats * 2
end
```

Une propriété s'écrit avec un point, une méthode avec deux points :

```lua
self.position = vec2(8, 8)
self:destroy()
sfx:play("Bip")
```

Une propriété composée s'écrit en entier ou composante par composante. Les champs sont `x, y` pour un `vec2`, `x, y, z` pour un `vec3` et `x, y, w, h` pour un `rect` :

```lua
self.position = vec2(8, 8)            -- la valeur entière
self.position.x = self.position.x + 1 -- une seule composante
camera.bound.w = 240                  -- un champ de rect
```

Une propriété en lecture seule (`scene.size`) refuse les deux formes.

Certains appels renvoient une référence à un élément matériel. Une référence vaut `0` si aucun slot n'est libre ; une référence devenue périmée ne fait rien.

```lua
local pas = sfx:play("Pas")
if pas:playing() then pas:stop() end
```

## Gameplay

Ce que tient et fait un acteur — transform, mouvement, physique, collision, animation, effets de game feel.

`actor:get("nom")` rend un acteur de la scène par son nom. **Un acteur appartient à sa scène** : le nom est local à la scène, donc « Cursor » peut exister dans autant de scènes qu'on veut, et `actor:get("Cursor")` vise toujours le Cursor de la scène en cours. La référence **peut valoir `nil`** — l'acteur a été détruit (`self:destroy()`), ou il n'existe pas dans cette scène — donc on la teste avant d'en appeler une méthode :

```lua
local cible = actor:get("Boss")
if cible ~= nil then
    cible:move_to(vec2(120, 80), 2)
end
```

On peut aussi adresser un acteur **par son index**, à partir de 1 (comme `data.Table[1]`) : `actor:get(i)` rend le i-ème acteur **vivant** de la scène, d'abord ceux posés dans l'ordre de la scène, puis ceux nés par `spawn`. `actor:count()` donne leur nombre, la borne de la boucle. Comme pour un prefab, détruire un acteur en cours de boucle décale les suivants :

```lua
for i = 1, actor:count() do
    local a = actor:get(i)
    if a ~= nil then a:hide() end
end
```

C'est ce qui remplace une cascade `if sel == 1 then actor:get("Unit1") elseif …` : `actor:get(sel)` suffit.

**Parcourir les instances d'un prefab.** Pour un prefab que la scène fait naître (`actor:spawn("Bullet", pos)`), ou dont elle pose des instances, `actor:count("Bullet")` donne le nombre d'instances **vivantes** et `actor:get("Bullet", i)` la i-ème, à partir de 1 : d'abord les instances posées dans la scène, puis celles nées par `spawn`. Un acteur posé est une instance du prefab tant qu'il en reste **lié** (mêmes composants, même script), qu'il affiche les mêmes sprites et le même Sfx, que le prefab est plat et que l'acteur n'est le parent d'aucun autre acteur posé. Un acteur posé qui s'en écarte reste un acteur à part, sous son nom :

```lua
for i = 1, actor:count("Bullet") do
    local b = actor:get("Bullet", i)
    if b ~= nil then b:hide() end
end
```

Détruire une instance en cours de boucle décale les suivantes, comme retirer un élément d'une liste. Cette boucle est rapide : tant que personne ne naît ni ne meurt, `actor:count("Bullet")` n'est pas recompté et `actor:get("Bullet", i)` reprend où le précédent s'est arrêté, donc parcourir toutes les instances coûte un seul parcours du pool, pas un par tour. Dès qu'un acteur naît ou meurt (y compris dans la boucle), la recherche repart du début : la réponse est toujours celle d'un parcours complet. Pour tout détruire d'un coup, `actor:clear("Bullet")` détruit toutes les instances vivantes du prefab (les instances posées comprises, leurs parties avec elles) et rend leur nombre. Comme `other:destroy()`, il n'appelle pas le `on_destroy` scripté de chaque instance, mais un SoundFX réglé pour jouer à la destruction joue. La référence rendue connaît les animations et les exports du prefab (`b:play_anim("boom")`, `b.speed = 3`). Un nom qui n'est pas un prefab de la scène est refusé au Build.

**Les parties d'une instance.** Un prefab à enfants naît en groupe : une racine et ses parties. `boss.Canon` désigne la partie `Canon` de l'instance que `boss` tient, quand le Build connaît le prefab de `boss` (`actor:spawn("Boss", pos)` ou `actor:get("Boss", i)`, dans un `local` ou une variable de tête). La partie se garde dans un `local` et se teste comme un acteur : `local c = boss.Canon`, `if c then c:hide() end`. Ses propriétés se lisent et s'écrivent directement en chaîne : `boss.Canon.position`, `boss.Canon.sprite_rotation = 90`. Elle vaut `nil` si `boss` vaut `nil`, a été détruit, ou si la partie elle-même l'a été ; un état d'animation cité sur la partie se juge dans les sprites de la partie (`boss.Canon:play_anim("tir")`). Les enfants d'un acteur **posé** se nomment de la même façon : `actor:get("Chef").Bras:hide()`, ou `local bras = chef.Bras` puis `bras.Pointe` (l'enfant est lui-même un acteur de la scène, ses propres enfants et ses exports se lisent). Avec `actor:get(i)` ou `other`, l'acteur n'est connu qu'au jeu : on ne nomme pas ses parties.

Dans l'autre sens, `a.root` rend l'acteur racine de l'instance (la racine elle-même pour une racine) et `a.parent` la partie dont `a` dépend : la racine, ou une autre partie. Ce sont des propriétés en lecture seule, qui rendent un acteur et s'enchaînent (`other.parent.position`). Une racine n'a pas de parent. Les deux rendent `nil` pour un acteur détruit. C'est ce qu'il faut dans un événement de collision, où `other` peut être un bras de boss : `local boss = other.root` donne le boss entier. Les mêmes propriétés valent pour les acteurs **posés** : `a.parent` est son parent de scène (le champ « Parent » de l'inspecteur) et `a.root` le sommet de la chaîne.

**Un parent et ses enfants.** La règle est la même pour un acteur posé et pour un prefab à parties. Détruire un acteur détruit ses enfants, et les leurs. Désactiver un acteur désactive ses enfants, mais le réactiver ne les réactive pas : chaque enfant se réactive lui-même (`boss.Bras:activate()`). Un enfant détruit ou désactivé seul ne touche pas à son parent, et un enfant désactivé ne suit plus son parent jusqu'à sa réactivation.

**Déplacer un enfant.** Un enfant suit son parent à un décalage fixe, celui de sa pose dans la scène. Écrire sa position (`self.position = ...`, `boss.Canon.position = ...`) ou le déplacer par `move`, `move_to` ou `apply_velocity` change ce décalage : l'enfant reste à l'endroit écrit, puis suit son parent à cette nouvelle distance. Le décalage se mesure contre la position du parent au moment de l'écriture. Un parent qui bouge puis place son enfant le met donc pile à l'endroit écrit ; un parent qui place son enfant puis bouge l'emmène avec lui. Une orbite s'écrit ainsi dans le script de l'enfant : `self.position = self.parent.position + vec2(r * math.cos(a) / 256, r * math.sin(a) / 256)`. La physique du moteur (gravité, corps Kinematic ou Rigid) ne déplace pas un enfant.

**Détruit ou désactivé.** `destroy()` supprime l'acteur : son emplacement redevient libre et il ne sera plus rendu par `actor:get`. `deactivate()` le met en sommeil (ni script, ni collision, ni affichage) mais il existe toujours : `actor:get("Porte")` le rend, ce qui permet de le réactiver par `activate()`, et un `spawn` ne prend pas son emplacement.

**Nommer un état d'animation sur un autre acteur.** `boss:play_anim("rage")` se résout au Build dans les sprites de l'acteur visé : le Build doit donc savoir lequel. Cela vaut quand l'acteur est désigné par un nom écrit en toutes lettres, `actor:get("Boss")` ou `actor:spawn("Bullet", pos)` (un prefab est un acteur), tenu dans un `local` du handler. Avec `actor:get(i)`, l'acteur n'est connu qu'au jeu : les méthodes sans nom d'état (`hide`, `move_to`...) restent permises, `play_anim("rage")` est refusé.
**Garder un acteur d'une image à l'autre.** Une variable en tête de script peut tenir la référence d'un acteur : déclarez-la `local cible = nil`, puis affectez-la dans un handler (`cible = actor:get("Boss")`, `cible = actor:spawn("Bullet", pos)`). Elle se lit comme un acteur (`if cible then cible:hide() end`, `cible.hp`), et vaut `nil` dès que l'acteur est détruit, même si un autre naît ensuite au même emplacement : la référence retient l'acteur, pas la place qu'il occupait. Un acteur seulement désactivé (`deactivate`) reste atteignable. Une variable de tête ne peut pas être *initialisée* par un acteur (la scène n'existe pas encore), et un tableau ne peut pas encore en tenir.

**Lire et écrire les exports d'un autre acteur.** Sur un acteur désigné par son nom, ses `exports` de type `int`, `float`, `bool` ou `enum` se lisent et s'écrivent par leur nom, sans préfixe : `boss.hp = boss.hp - 1`, `boss.state = "RAGE"`, `if boss.state == "RAGE" then ... end`. Une étiquette d'`enum` se vérifie au Build. Un export inconnu est refusé avec la liste de ceux que l'acteur déclare. Seuls les `exports` sont visibles de l'extérieur : les autres variables du script restent privées.

Les autres types s'écrivent chacun à leur façon. Un **vecteur ou un rectangle** se donne par son constructeur et se lit champ par champ : `boss.home = vec2(8, 9)`, `boss.home.x = 3`, `local h = boss.home` puis `h.x`. Faites passer la valeur par un `local` avant de l'utiliser dans un calcul de vecteurs (`boss.home + vec2(1, 1)` n'est pas typé).

Depuis un autre script, les **références** (`actor_ref`, `scene_ref`, `sfx_ref`) et les **textes** (`string`) s'écrivent et se comparent avec une valeur entre guillemets (`boss.target = "Player"`, `if boss.target == "Player" then ... end`). Cette lecture renvoie un identifiant interne. Pour manipuler l'acteur directement, utilisez le nom nu de l'export `actor_ref` dans le script qui le déclare.

**Un acteur disparu.** Une action sur une référence dont l'acteur a été détruit ou vaut `nil` n'a aucun effet, et ne fait pas planter la ROM : l'appel est sauté (une lecture rend 0). Un build debug l'écrit dans le log mGBA (`warning: hide() skipped, the actor is destroyed, inactive or nil`). Un acteur seulement **désactivé** existe toujours : ses exports se lisent et s'écrivent, et `activate`, `deactivate` et `destroy` s'appliquent ; les autres actions (bouger, animer, afficher) sont sautées tant qu'il dort. Les **propriétés** suivent la même règle : lire `boss.position` ou `boss.Canon.visible` sur un acteur disparu rend 0, et écrire `boss.position = vec2(1, 2)` est sauté, avec le même avertissement en build debug (`warning: reading position skipped, the actor is destroyed or nil`). Rien n'oblige à tester avant d'appeler, `if boss then` reste le moyen d'éviter ce cas.

`self.direction` est la **trajectoire** : calculée depuis la vitesse, elle retombe à 0 à l'arrêt. `self.facing` est le **regard** : la dernière direction non nulle, conservée à l'arrêt, qui choisit la direction d'animation et la visée d'une interaction. Les deux se lisent et s'écrivent en vecteur ou en boussole (`self.facing = vec2(0, -1)`, `self.facing = "north"`) ; `self.facing_auto` dit si le regard suit le mouvement. Pour réagir à un appui devant un acteur, utilisez l'événement `on_interact(who)`.

## Décor

Le panneau **API**, section **Décor**, détaille les fonds tuilés, les palettes, les fenêtres et le mélange de couleurs.

Pour un fond 4 bpp à plusieurs sous-palettes, `layer.pal_bank` donne la banque de la première sous-palette. Les banques peuvent être disjointes. Un calcul comme `layer.pal_bank + 1` peut donc viser une autre palette que la deuxième sous-palette du fond.

`palette:bg_bank(n)` et `palette:obj_bank(n)` rendent une banque de palette (0 à 15) de l'un des deux pools. Ses méthodes `get_color`, `set_color`, `replace` et `reset` lisent et changent ses couleurs. Une couleur s'écrit `palette:rgb(r, g, b)`, chaque canal de 0 à 31 : c'est la précision du GBA, et un nombre écrit en clair hors de cette plage est refusé. L'index 0 d'une banque est transparent et n'est jamais écrit. Une écriture vaut pour tout ce qui cite la banque, et elle apparaît à l'écran à l'image suivante.

```lua
local ciel = palette:bg_bank(3)
ciel:set_color(5, palette:rgb(31, 16, 0))
ciel:reset()   -- les couleurs du début de la scène
```

Les effets de palette se posent sur une banque, ou sur un pool entier avec `palette:bg_pool()` et `palette:obj_pool()`. Ce sont `fade(couleur, intensité)` (un fondu vers une couleur), `grayscale(intensité)` et `invert(intensité)`. L'intensité va de 0 (aucun effet) à 16 (effet complet), comme le fondu matériel du mélange. Un effet est un réglage : il reste posé jusqu'à ce qu'on le remette à 0, et il s'applique aussi aux couleurs écrites après lui. `get_color` rend toujours la couleur d'origine. L'effet d'une banque épargne son index 0, alors que celui d'un pool l'atteint : un fondu de tout le pool BG fond aussi la couleur de fond de l'écran. L'effet de la banque passe avant celui du pool. Une nouvelle scène part sans effet.

```lua
palette:obj_bank(2):fade(palette:rgb(31, 0, 0), 12)   -- un sprite touché vire au rouge
palette:bg_pool():grayscale(16)                        -- le décor en noir et blanc
palette:bg_pool():grayscale(0)                         -- retiré
```

Un effet vise une banque, pas un acteur : tout ce qui cite la banque le reçoit, y compris d'autres sprites qui la partagent.

`rotate(premier, nombre, crans)` fait tourner une plage de couleurs d'une banque : les index `premier` à `premier + nombre - 1` montrent leurs couleurs décalées de `crans`, vers l'arrière si le nombre est négatif. C'est un réglage, comme un effet : les couleurs d'origine ne bougent pas, et une couleur changée pendant la rotation continue de tourner. Pour faire couler de l'eau, on augmente les crans au fil du temps. Un nombre de 0 arrête la rotation. La plage reste dans 1-15, l'index 0 ne tourne jamais. Une nouvelle scène arrête toutes les rotations.

```lua
palette:bg_bank(2):rotate(1, 4, scene.frame / 8)   -- quatre bleus qui tournent toutes les 8 images
```

## Son

Effets, musique et jingles. Voir le panneau **API**, section **Son**.

## Texte et interface

`text.draw` accepte un littéral pour afficher rapidement un texte dans un projet monolingue :

```lua
text:draw(2, 2, "Bonjour !")
```

Au Build, ce littéral devient une entrée interne de la table de textes. Il n'est pas visible dans l'écran **Text** et ne peut donc pas être traduit. Dès qu'une langue est déclarée dans le projet, le Build le signale par un avertissement.

Pour un texte traduisible ou qui contient une valeur, créez une entrée dans l'écran **Text**. Une clé, telle que `"dialogue_garde_01"`, est passée à `text.draw` ou à `draw` sur une zone de texte (`interface:get("bulle"):draw("dialogue_garde_01")`). Pour afficher une valeur, utilisez un marqueur de valeur dans l'entrée de texte, plutôt qu'une concaténation :

```text
Score : $score_joueur
```

```lua
global.score_joueur = 12
text:draw(2, 2, "score")
```

### Balisage dans l'écran Text

Les textes créés dans l'écran **Text** peuvent contenir des balises. Elles ne
s'affichent pas telles quelles : elles règlent le rendu du fragment concerné.
Par exemple, une police de titre peut être utilisée au milieu d'une phrase :

```text
Vous recevez [font=Titre]Niveau suivant[/font] !
```

`Titre` doit être le nom d'une police du projet. La balise est toujours
fermée : elle ne change pas la police du texte qui suit. La police de la zone
reste responsable de l'interligne ; `[font=…]` change les glyphes et leur
largeur, pas l'espacement vertical. La barre de balisage de l'écran **Text**
propose les polices connues et entoure la sélection.

Les mêmes textes acceptent aussi `[speed=n]`, `[pause=n]`, `[wave]…[/wave]`,
`[shake]…[/shake]`, `[color=n]…[/color]`, `[icon=nom]` et `$valeur`.

Une liste se pilote par ses propriétés : `menu.index`, `menu.first`, `menu.count`, et sa méthode `menu:row(n)` qui rend la zone de texte d'une rangée (`local menu = interface:get("Menu")`). Une liste fixe gère sa navigation sans script supplémentaire. `menu.count` s'écrit pour les listes défilantes. `menu:activate()` et `menu:deactivate()` lui donnent ou lui retirent la croix directionnelle.

`interface:get("Nom")` rend une référence du **type réel** de l'élément — liste, image, zone de texte, ou conteneur. Le cycle de vie (`:show()`, `:hide()`, `.visible`) est commun ; le reste appartient au type : `heart.state = "vide"` et `cursor.offset = vec2(0, 16)` pour une image, `box:draw("clé")` et `box.reading` pour une zone de texte.

Le nom est local à la scène. Deux scènes peuvent donc chacune contenir un élément
nommé `score` : le build le résout parmi les interfaces posées dans la scène du
script. Deux interfaces d'une même scène ne peuvent pas partager ce nom, car la
référence deviendrait ambiguë.

## Données

Sauvegarde et tableaux. `save.write`/`save.read` — voir le panneau **API**, section **Données**. Pour une table de données du projet (`data.table.Objets`), voir `#data.table.Objets` ci-dessus (« Le langage ») et l'écran **Data**.

Le module `data` porte un niveau par **nature** de donnée, et la nature se lit donc dans le code :

```lua
local prix = data.table.Objets[i].prix     -- une table du PROJET : des colonnes nommées
local sol  = data.grid.Terrain:value_at(x, y)  -- une grille de la SCÈNE : la case qui contient ce point
local coin = data.grid.Terrain[1][1]       -- la même grille, par case : colonne, puis rangée
```

Une **table** a un contenu différent d'une colonne à l'autre et vit dans le projet : elle est la même partout. Une **grille** a un contenu identique dans toutes ses cases, retrouvées par leur position, et appartient à **sa scène** : `data.grid.Terrain` dans le script de la scène 2 désigne le terrain de la scène 2.

Les deux sont `const` en ROM : elles se lisent, elles ne s'écrivent pas. Pour une valeur qui change en jeu, une variable globale, un tableau de travail, ou une **grille RAM** (voir plus bas).

Sur une grille peinte (`data.grid`) :

- `:value_at(x, y)` prend des **pixels monde**, comme `collision.tile_at`, et rend la case qui contient ce point. Hors de la grille vaut `0`, comme hors de la carte de collision.
- `[x][y]` prend des **cases**, la colonne puis la rangée, numérotées à partir de 1 comme tout tableau. Un index écrit en clair est borné au build.
- Le pas d'une grille est une puissance de deux (8, 16 ou 32 px) : passer d'un pixel à une case est un décalage de bits, la console n'ayant pas d'instruction de division.
- Les valeurs nommées de sa légende sont des constantes du build.

### Une grille de travail (`grid`)

Une grille peinte est en lecture seule. Pour une grille **calculée par le jeu** (une carte de portée, une zone de danger), `grid` déclare une grille en RAM, modifiable, comme `array` déclare un tableau :

```lua
local portee = grid(30, 20, 16)   -- 30 colonnes, 20 rangées, des cases de 16 px
portee[4][7] = 3                   -- écriture par case : colonne, puis rangée, à partir de 1
local c = portee[4][7]             -- lecture par case
local v = portee:value_at(px, py)  -- la case qui contient un point du monde, en pixels
for x = 1, portee.cols do for y = 1, portee.rows do ... end end
```

- Les deux premiers nombres sont les **colonnes** et les **rangées** (des cases, pas des pixels). Le troisième, facultatif, est le **pas** d'une case en pixels (8, 16 ou 32, 16 par défaut), pour `:value_at`.
- Une case tient sur **un octet** (valeurs de 0 à 255), remplie de zéros au départ.
- `:value_at(x, y)` lit la case d'un point du monde ; hors de la grille vaut `0`. `portee.cols` et `portee.rows` donnent la taille.
- `:contains(px, py)` dit si le point monde `(px, py)` **tombe dans la grille** : il distingue une position hors grille d'une case qui porte réellement la valeur `0`, que `value_at` seul ne sépare pas.
- `:fill(v)` met **toutes** les cases à `v`. `:fill_rect(x, y, w, h, v)` remplit un **rectangle** de cases, l'origine `x, y` à partir de 1, `w, h` en cases ; la partie hors grille est ignorée, jamais un débordement.
- `:copy_from(source)` recopie `source` case pour case dans la grille : les deux grilles doivent avoir les **mêmes** colonnes, rangées et pas (vérifié au build quand c'est connu). Utile pour cloner une grille peinte ou un masque avant de le modifier au runtime.
- `:regions(out)` découpe la grille en **régions connexes** : deux cases voisines de **valeur égale** appartiennent à la même région (voisinage à 4). Chaque case reçoit dans `out` l'**id de sa région**, de `1` à `N` (toute case est étiquetée, les `0` compris), et la méthode retourne `N`, le nombre de régions.
- Comme `array`, une grille se **déclare dans un `local`** et ne se réaffecte pas nue (`portee = …` est refusé) ; on écrit ses cases.

### Analyser une grille (`navigation`)

Une grille est un **type de donnée** : lire, écrire, découper. L'**analyse de passage** (collision, ligne de vue, propagation de coût, chemin, champ de directions) passe par le module `navigation`, qui prend la grille en **argument**. Il n'invente pas de types `obstacles`, `couts` ou `flow` : une grille reste une grille.

**Couche moteur**, composable, une grille par rôle :

- `navigation:sample_collision(out)` remplit `out` depuis la **carte de collision vivante** de la scène (celle que `collision:fill_rect` peut modifier) : chaque case reçoit `1` si une de ses sous-tuiles de 8 px n'est pas vide (conservateur), `0` sinon. La grille et la carte partagent l'origine `(0, 0)`.
- `navigation:spread_from(out, x, y, budget[, terrain, couts[, bloque]])` écrit dans `out` une **carte de portée à coût** depuis la case `x, y` (à partir de 1). **`terrain` et `couts` sont facultatifs** : sans eux, le coût est **uniforme** de 1 par pas. Avec eux, `terrain` est une grille et `couts` un `array` indexé par la valeur de terrain (un coût nul ou négatif, ou une valeur hors table, est un **mur**) ; `bloque` est une grille d'occupation facultative. Une case atteinte porte son coût cumulé (plafonné à 254), une case hors de portée vaut `255`. Quatre directions.
- `navigation:path_to(cost_map, x, y, out)` relit la carte de coûts pour écrire le **chemin** vers la case `x, y` dans l'`array` `out` : chaque pas est une **direction de 0 à 3** (0 droite, 1 gauche, 2 bas, 3 haut), rangés de la **source vers la cible**, prêts à rejouer. Retourne le **nombre de pas** écrits, borné par la taille de `out` ; `0` si la cible est hors de portée.
- `navigation:make_flow(cost_map, out)` lit la **carte de coûts** et écrit dans `out` une **carte de flux** : chaque case reçoit la **direction de 0 à 3** vers son voisin le moins cher (le pas vers la source), `4` pour la case source (arrivé) et `255` pour une case hors de portée. Calculée une fois, elle laisse N agents naviguer en lisant une seule case (`out[x][y]`).
- `navigation:line_of_sight(blockers, x0, y0, x1, y1)` dit si la **ligne de vue** entre deux cases est **dégagée** sur la grille de blocage `blockers` (une case non nulle bloque) : le tracé est un Bresenham fin, les deux extrémités ne sont **pas** testées. Rend `true` si rien ne bloque, `false` sinon. La grille de blocage est une **règle de jeu** (buisson, fumée, case tactique), pas forcément la collision physique.

**Couche itération**, le cas le plus courant (poursuivre une cible en contournant les murs) en une grille et deux appels :

- `navigation:flow_to(out, position[, budget])` remplit `out` d'un **champ de flux** vers une **position monde** (un vec2, en pixels), en contournant la collision vivante. En interne : `sample_collision` + propagation à coût uniforme + flux, avec son propre tampon. `budget` facultatif plafonne la portée. La grille est bornée à **1024 cases** (le tampon interne) ; au-delà, on enchaîne `spread_from` et `make_flow` à la main.
- `navigation:direction_at(flow, position)` lit le champ de flux à une **position monde** (vec2) et rend le **pas unitaire** (un vec2, -1/0/1 par axe) vers la source ; `(0, 0)` à la source ou hors de portée. Ex : `self:move_and_collide(navigation:direction_at(flow, self.position) * 2)`.

**Lecteurs de confort**, qui cachent les valeurs réservées d'une carte de coûts ou d'un flux, à une **position monde** (vec2) :

- `navigation:reachable(cost_map, position)` dit si la case de `position` est **atteignable** sur une carte de coûts (cache la sentinelle `255` ; hors grille vaut non atteignable).
- `navigation:cost_at(cost_map, position)` rend le **coût cumulé** de la case de `position`, ou `-1` si elle est hors de portée ou hors grille, sans imposer de connaître les coordonnées de case ni les valeurs réservées.
- `navigation:arrived(flow, position)` dit si `position` est la **source** d'un champ de flux (arrivé) : il distingue « à destination » de « aucune direction possible », que `direction_at` donne tous deux comme le vecteur nul.

**Déplacement sans grille.** La navigation calcule aussi un déplacement à partir de **positions** seules, sans carte : elle rend un `vec2` de déplacement (en pixels), **sans état** et **sans grille**, que le script applique avec `self:move_and_collide(delta)`. Les positions sont en **monde** (vec2) ; tout est calculé en entiers.

- `navigation:approach(position, target, stop_radius, slow_radius, max_speed)` rend le déplacement vers `target` : **nul** dans `stop_radius`, puis **ralenti** linéairement jusqu'à `max_speed` entre `stop_radius` et `slow_radius`, et plein régime au-delà. Rejoindre un repère sans osciller autour. Ex : `self:move_and_collide(navigation:approach(self.position, p.position, 8, 48, 2))`.
- `navigation:keep_distance(position, target, min_distance, max_distance, speed)` **rapproche** au-delà de `max_distance`, **éloigne** sous `min_distance`, et rend `(0, 0)` dans la bande voulue. Un ennemi à distance, un compagnon, une zone de confort, sans règle de combat.

## Script

Ce qui étend le script lui-même : variables réglables par instance, séquences, fonctions mathématiques.

### Bibliothèques et scripts attachés

Un script attaché à une scène, un Actor, une Area, une caméra ou un Prefab est référencé par son **nom logique**,
sans chemin ni extension. Son fichier peut être rangé ou déplacé librement dans les dossiers de scripts : ses attaches
ne changent pas tant que son nom reste le même.

Les bibliothèques statiques s'importent avec la même règle :

```lua
local patrol = require("Patrol")
```

Un fichier marqué `-- @module` sert à découper un script long. Un fichier marqué `-- @behavior` désigne une logique
de gameplay partagée. Les deux sont appelés explicitement par le script propriétaire, par exemple
`patrol.update(self)`. Leur nom doit être unique, quelle que soit leur nature. Renommer un script propage son nouveau
nom aux attaches et aux imports `require("Nom")` du projet.

### Variables exposées (`exports`)

Une table `exports` déclarée au premier niveau expose des variables **réglables par instance** depuis l'inspecteur. Des acteurs ou des Areas qui partagent un script peuvent donner des valeurs différentes à ses exports. Par exemple, trois gardes peuvent utiliser le même `Patrol.lua`, chacun avec sa vitesse.

```lua
exports = {
    speed = { type = "int",  default = 5 },
    angry = { type = "bool", default = false },
    team  = { type = "enum", default = "RED", values = {"RED", "BLUE"} },
}

function on_update()
    self.position = self.position + vec2(speed, 0)   -- on la LIT comme une variable
    if angry then speed = speed + 1 end              -- et on peut la RÉÉCRIRE
end
```

- **On utilise un export par son nom nu.** On peut le lire et le réassigner, sauf pour `actor_ref`, qui se lit comme une référence d'acteur.
- **Un `enum` se compare et s'affecte par son étiquette** : `if team == "RED" then … end`, `team = "BLUE"`. Le build la remplace par son index et refuse une étiquette absente de `values`. Le nombre (`team == 1`) reste accepté, mais l'étiquette se relit mieux.
- **La valeur réglée sur l'instance** l'emporte sur le `default` ; sans réglage, c'est le `default`.
- **Tous les types sont réglables par instance**, avec la valeur portée jusqu'au jeu :
  - `int`, `float`, `bool`, `enum` — entiers au runtime (`float` est tronqué, un `enum` vaut l'index de son étiquette).
  - `string` — le texte devient une **entrée de la table de textes** (comme un littéral passé à `text.draw`) : traduisible, et un simple index au runtime. On l'utilise donc là où un texte est attendu (`text:draw(label)`).
  - `actor_ref` désigne par son nom un acteur placé dans la scène de l'instance.
  - `scene_ref` et `sfx_ref` désignent une scène ou un effet sonore par son nom.
  - `vec2`, `vec3`, `rect` — des **valeurs composées** (`{x, y}`, `{x, y, w, h}`), lisibles champ par champ (`home.x`).
- **Le nom d'un export ne peut pas être** celui d'un champ d'acteur (`position`, `velocity`…), d'une variable globale, ni d'un mot de l'API (`input`, `wait`…) — le build le refuse.
- **Une variable seulement LUE ne coûte rien** (acteur posé) : le build la fond dans le code. Seule une variable réécrite occupe de la mémoire. Régler `speed` sur dix gardes qui ne font que la lire n'ajoute aucun octet.

#### Déclarer l'unité d'un entier (`unit`)

Un entier qui mesure une vitesse, une distance ou une durée peut dire **ce qu'il mesure**. L'inspecteur le règle alors dans cette unité, affiche à côté ce que la valeur vaut dans l'unité du matériel, et le build applique le facteur une seule fois. Le script, lui, lit toujours l'unité du matériel : la multiplication ne s'écrit plus dans le code.

```lua
exports = {
    move_speed = { type = "int", unit = "px/f", default = 2, min = 0, max = 8 },
}

function on_update()
    local body = self:physics_body()
    body.velocity = vec2(move_speed, body.velocity.y)   -- déjà en Q8 : pas de « * 256 »
    body:apply_velocity()
end
```

| `unit` | ce que la valeur mesure | unité du matériel |
| --- | --- | --- |
| `px` | une distance | le pixel |
| `tile` | une distance | 8 pixels |
| `px/f` | une vitesse | le Q8 (256 = 1 pixel par frame) |
| `px/f²` | une accélération | le Q8 |
| `s` | une durée | la frame (60 par seconde) |

- **`default`, `min` et `max` sont dans l'unité déclarée** : une vitesse de 2 px/f atteint le jeu à 512.
- **Le bouton de mode du champ** passe de l'unité déclarée à celle du matériel. La valeur ne change pas, seule l'unité de saisie change : une valeur intermédiaire (279, soit 1,09 px/f) se pose dans l'unité du matériel, qui la montre traduite.
- **`unit` ne s'applique qu'à un `int`**, et `px/f2` est accepté à la place de `px/f²` pour un clavier qui n'a pas le caractère.
- Une valeur réglée avant la déclaration de l'unité, ou saisie dans l'unité du matériel, reste lue telle quelle : elle est déjà dans la bonne unité.

#### Utiliser un export `actor_ref`

Dans le script qui le déclare, `Rock` se lit comme une référence d'acteur. On peut appeler `Rock:hide()`, lire `Rock.position` ou stocker la référence dans une variable locale avec `local r = Rock` dans un événement. Un champ vide (`default = ""`) ou un acteur détruit donne `nil`. Le test `if Rock then` permet d'agir seulement si l'acteur existe.

Le script ne peut pas réassigner `Rock`. La cible se choisit dans l'inspecteur de chaque instance. Voir l'exemple du rocher dans le [guide des Areas](guides/faire-vivre/zones-area.md).

#### Régler un prefab au spawn

Une instance créée au runtime avec `actor.spawn` n'a pas de fiche éditeur : ses exports se règlent **au moment du spawn**, par une table facultative en 3ᵉ argument.

```lua
local b = actor:spawn("Bullet", vec2(116, 76), { speed = 8, team = "RED" })
```

- **Les clés absentes gardent la valeur réglée sur le prefab** (dans l'éditeur), sinon le `default` du script.
- La table s'écrit **en début de ligne** ou dans un `local x = actor:spawn(...)` — pas au milieu d'une expression.
- Ses clés doivent être des exports du prefab. Les valeurs suivent le type : un littéral pour un scalaire (`speed = 8`), un nom entre guillemets pour une référence ou une string (`boom = "Pop"`, `tgt = "Enemy"`), un constructeur pour un composite (`vel = vec2(1, 2)`). Sur un prefab poolé, chaque instance garde sa propre valeur.

### Séquences

Une séquence est une fonction `on_sequence_<nom>`. Elle attend avec `wait(frames)` ou `wait_until(condition)`, et avance dans l'ordre de ses lignes.

`wait_signal("porte_ouverte")` attend un signal nommé émis par `signal:emit("porte_ouverte")`.
Le nom est une chaîne littérale en `snake_case`. Un signal émis pendant une image
est livré à l'image suivante. Plusieurs séquences peuvent reprendre sur cette
même livraison ; les signaux plus anciens ne sont pas conservés.
Pour conserver la charge utile, déclarez des variables locales avant l'attente :
`wait_signal("porte_ouverte", valeur, emetteur)`. Les sorties sont facultatives,
mais l'émetteur vient après la valeur. Initialisez `valeur` avec un entier
(par exemple `local valeur = 0`) et `emetteur` avec `nil`. Si plusieurs signaux de ce nom arrivent
pendant la même image, le premier fait foi. Un émetteur invalide devient `nil`.
Les scripts d'Area reçoivent les signaux lorsque l'Area est active ; une caméra
les reçoit lorsqu'elle est la caméra active. Leurs handlers s'écrivent aussi
`on_signal_<nom>(emitter, value)`.

- Elle s'arrête seule à la dernière ligne.
- À sa fin naturelle, elle émet `sequence_<nom>_finished` si ce nom est référencé
  dans la scène. L'émetteur est l'acteur propriétaire, ou `nil` pour une scène,
  une Area ou une caméra ; la valeur est `0`. `sequence:stop` ne l'émet pas.
  Le signal arrive à l'image suivante. Si la file est pleine, la séquence
  attend une place avant de se déclarer terminée.
- Ses variables locales survivent à une attente.
- `wait_until` réévalue son expression à chaque frame.
- Une attente est seule sur sa ligne, au premier niveau de la séquence ou dans un `for` borné.
- Une condition qui ne peut jamais devenir vraie est refusée au Build.

Chaque attente ajoute une frame au déroulement de la séquence.

### Le module `math`

`math` est le module du moteur, en entiers. Il expose exactement :

```text
abs   atan2   clamp   cos   ease   lerp   max   min   rand   sign   sin   sqrt
```

- `math.sin` et `math.cos` reçoivent des degrés, pas des radians.
- Le hasard s'écrit `math.rand(min, max)`.
- Il n'y a pas d'arrondi. Les valeurs sont déjà entières.

| Vous écrivez | À la place |
| --- | --- |
| `math.floor(x)` | Rien : `/` tronque déjà. |
| `math.ceil(x)` | `(a + b - 1) / b` pour une division positive arrondie au-dessus. |
| `math.random(a, b)` | `math.rand(a, b)` |
| `math.pi` | Des angles en degrés. |
| `math.pow(x, n)` | Une multiplication explicite, par exemple `x * x`. |
| `math.fmod(a, b)` | `a % b` |

Les autres noms de Lua qui ne sont pas proposés sont `math.huge`, `math.modf(x)` et `math.randomseed(n)`.

## Scène

Scène, caméra et langue.

`lang:get()` rend la langue active. `lang:set(code)` la modifie et recharge la scène courante. Pour mémoriser ce choix, conservez la valeur dans une globale persistante puis utilisez `save.write`.

## Joueur

Entrées (accords, séquences, axes). Voir le panneau **API**, section **Joueur**.

## Écritures refusées

Le Build refuse les éléments suivants :

| Vous écrivez | À la place |
| --- | --- |
| `for k, v in pairs(t) do … end` | `for i = 1, #t do … end` |
| `repeat … until c` | `while true do … if c then break end end` |
| `goto etiquette` ou `::etiquette::` | `break`, `return` ou un `if` |
| `do … end` | Écrivez son contenu directement. |
| `local function f()` | `function f()` au premier niveau |
| Une fonction dans un handler | Déclarez-la au premier niveau. |
| `local f = function() … end` | Une fonction n'est pas une valeur. |
| `...` | Les arguments variables n'existent pas. |
| `a .. b` | Une entrée de texte et ses marqueurs de valeur. |
| `a ^ b` | Multipliez explicitement, par exemple `x * x`. |
| `a // b` | `/` effectue déjà une division entière. |

## Bibliothèque standard Lua

La bibliothèque standard de Lua n'est pas embarquée dans la ROM. Les cas usuels ont les équivalents suivants :

| Vous cherchez à faire | Utilisez |
| --- | --- |
| Formater ou assembler du texte | L'écran **Text** et les marqueurs de valeur. |
| Ajouter à une collection dynamique | Un tableau de taille fixe et un compteur. |
| Parcourir un tableau | `for i = 1, #t do`. |
| Lire l'heure | `scene.frame` pour compter les frames. |
| Ouvrir un fichier | `save.write` et `save.read` pour la SRAM. |
| Afficher une trace | `debug:log(...)`, visible dans mGBA et retiré des builds release. |
| Gérer une erreur ou une exception | Un `if` qui contrôle et corrige la valeur. |
| Choisir entre plusieurs valeurs (`switch`) | `if x == 1 then … elseif x == 2 then … else … end`. Le `else` joue le rôle de `default`. |
| Charger une bibliothèque statique | `require("Nom")`. Voir [Bibliothèques et scripts attachés](#bibliothèques-et-scripts-attachés). |

Il n'y a pas de `string`, `table`, `os`, `io`, `coroutine`, `utf8`, métatable, fonction de réflexion ni chargement de code à l'exécution.

Pour rechercher une forme Lua précise dans une erreur, voici les appels refusés les plus courants :

| Catégorie | Écritures concernées |
| --- | --- |
| Console et erreurs | `print(x)`, `assert(c)`, `error(msg)`, `pcall(f)`, `xpcall(f, h)` |
| Collections Lua | `pairs(t)`, `ipairs(t)`, `next(t)`, `table.insert(t, v)`, `unpack(t)`, `select(n, ...)` |
| Chaînes et types | `string.format(…)`, `tostring(x)`, `tonumber(s)`, `type(x)`, `utf8.char(…)` |
| Métatables | `setmetatable(t, mt)`, `getmetatable(t)`, `rawget(t, k)`, `rawset(t, k, v)`, `rawequal(a, b)`, `rawlen(t)` |
| Fichiers et code | `os.time()`, `io.open(…)`, `package.path`, `dofile(chemin)`, `load(src)`, `loadfile(chemin)`, `loadstring(src)`, `collectgarbage()` |
| Coroutines | `coroutine.create(f)` |
| Aiguillage | `switch(x, { [1] = function() … end })` |

Une fonction écrite `function f() … end, dans un corps` ou `function objet:methode() … end` est également refusée. Déclarez une fonction privée au premier niveau. `local function f() … end` n'est pas une forme disponible.

L'affectation multiple est valide, comme en Lua : `x, y = 0, 0`, ou `a, b = b, a` pour échanger deux valeurs. Toutes les valeurs sont lues avant la première affectation. Une affectation `a, b = 1`, avec moins (ou plus) de valeurs que de cibles, est en revanche refusée : il n'y a pas de `nil` à donner aux cibles en trop, et une fonction ne rend qu'une valeur.

Le build refuse aussi, avec un message qui nomme la faute :

- **Deux fonctions de même nom**, par exemple deux `function on_update()`. Fusionnez-les.
- **Un nom qui ressemble à un événement sans en être un** (`on_updat`, `onUpdate`). Une fonction en `on_…` serait ignorée ; le message propose le bon nom.
- **Une chaîne comme opérande** (`n + "a"`, `other_box == "x"`). Une chaîne est un nom résolu au build, pas une valeur calculable. Seuls les noms attendus l'acceptent : un argument de l'API, une propriété comparée par nom (`self.direction == "west"`) et l'étiquette d'un `enum`.
- **Un pas de boucle nul** (`for i = 1, 10, 0`), qui ne finirait jamais.
- **Un `vec2`, `vec3` ou `rect` utilisé comme un nombre.** Il n'est pas une condition (`if v then` : testez `v.x ~= 0`), ne se nie pas avec `-v` (écrivez `v * -1`) et ne se mêle pas à un entier à l'affectation (`count = v`).
- **Un tableau utilisé comme valeur** (`n = t`, `t = 5`). On lit et on écrit ses éléments : `t[i]`.
- **`break` hors d'une boucle**, et **`return` avec une valeur dans un handler**. `return` seul quitte le handler ; seule une fonction privée rend une valeur.
- **Un paramètre de handler que le moteur ne passe pas** (`on_update(dt)`). Un handler reçoit ses paramètres sous leur nom : `other`, `my_box`, `other_box` pour un contact, `normal_x`, `normal_y` pour `on_tile_collide`, `who` pour `on_interact`, `area` et `my_box` pour `on_area_enter`, `on_area_collide` et `on_area_exit`, `other` et `other_box` pour les `on_actor_*` d'un script d'Area (cf. [Zones de jeu](guides/faire-vivre/zones-area.md)). On peut en déclarer moins.
- **Un export `enum` incohérent** : sans `values`, avec une étiquette en double ou dont le `default` n'en fait pas partie. Un `int` dont le `default` est un texte est refusé de la même façon.

## Comprendre les erreurs

Une erreur arrête le Build : le code produit ne serait pas valable. Un avertissement laisse le Build continuer, mais indique une situation probablement involontaire. Les diagnostics indiquent le fichier et la ligne lorsqu'ils sont disponibles.
