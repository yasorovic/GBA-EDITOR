# Signaux

Ce guide fait **communiquer des acteurs** sans qu'ils s'appellent directement : un levier qui ouvre une
porte, un interrupteur qui réveille des ennemis, une séquence qui en attend une autre. Un **signal** est
un fait de jeu annoncé à toute la scène ; les scripts intéressés y réagissent, les autres l'ignorent.

**Ce qu'il vous faut :** deux acteurs avec un composant **Script** (par exemple un `Levier` et une
`Porte`). Pour réagir à un appui du joueur, voir [Interaction](interaction.md) ; pour les suites
d'actions dans le temps, la section Séquences de la [référence de scripting](../../scripting-reference.md).

## 1. Émettre et recevoir

L'émetteur annonce un fait avec `signal:emit("nom")`. Le nom est une chaîne littérale, en minuscules et
avec des `_`. Tout script qui définit un handler `on_signal_<nom>` le reçoit.

Le levier, quand on l'actionne :

```lua
-- Script du Levier
function on_interact(who)
    signal:emit("lever_pulled")
end
```

La porte, qui écoute :

```lua
-- Script de la Porte
function on_signal_lever_pulled()
    self:play_anim("open")
end
```

Le levier ne connaît pas la porte, et la porte ne connaît pas le levier : ils se croisent par le nom du
signal. Plusieurs portes peuvent écouter le même signal, ou aucune. Le signal est reçu à l'**image
suivante**, avant `on_update`.

## 2. La charge utile

`emit` transmet une valeur au handler : d'abord l'**émetteur**, puis une **valeur**.

```lua
-- Un levier numéroté annonce lequel a été tiré
signal:emit("lever_pulled", self, 2)
```

```lua
function on_signal_lever_pulled(emitter, value)
    if value == 2 then
        self:play_anim("open")
    end
end
```

`emitter` est l'acteur qui a émis, `value` un entier. Les deux sont facultatifs côté réception : un
handler peut n'en déclarer aucun.

## 3. Attendre un signal dans une séquence

Dans une séquence (`on_sequence_<nom>`), `wait_signal("nom")` suspend le déroulement jusqu'à ce que le
signal arrive. Utile pour synchroniser deux acteurs : un garde qui attend l'alarme avant de bouger.

```lua
function on_sequence_garde()
    -- attend l'alarme, immobile
    wait_signal("alarm")
    self:play_anim("run")
    sequence:start("patrol")
end
```

Pour garder la charge utile, déclarez les variables **avant** l'attente ; l'émetteur vient après la
valeur :

```lua
function on_sequence_garde()
    local valeur = 0
    local emetteur = nil
    wait_signal("alarm", valeur, emetteur)
    -- valeur et emetteur portent maintenant ce que l'émetteur a passé
end
```

Si plusieurs signaux de ce nom arrivent dans la même image, le premier fait foi.

## 4. Savoir qu'une séquence est finie

Une séquence émet elle-même un signal à sa **fin naturelle** (sa dernière ligne, pas un
`sequence:stop`) : `sequence_<nom>_finished`. Enchaînez une réaction sans surveiller la séquence image
par image :

```lua
-- Quand la séquence "intro" du boss se termine, la musique de combat démarre
function on_signal_sequence_intro_finished()
    music:play("boss_theme")
end
```

Ce signal n'est émis que si son nom est **référencé** quelque part dans la scène (un handler, un
`wait_signal`). L'émetteur est l'acteur propriétaire, ou `nil` pour une scène, une Area ou une caméra ;
la valeur est `0`.

## À savoir

- La file est **locale à la scène**, limitée à **16 signaux par image**, et vidée à chaque transition
  de scène. `signal:emit` renvoie `false` si la file est pleine.
- Un signal ne garde pas de mémoire : il n'est livré qu'à l'image suivante. Qui n'écoutait pas à ce
  moment-là ne le reçoit pas.
- Une **Area** reçoit les signaux tant qu'elle est active ; une **caméra**, tant qu'elle est la caméra
  active. Leurs handlers s'écrivent aussi `on_signal_<nom>(emitter, value)`.
- Un signal n'impose pas d'ordre d'appel : c'est une annonce, pas un appel de fonction. Pour appeler un
  comportement précis, c'est le script propriétaire qui l'invoque.
