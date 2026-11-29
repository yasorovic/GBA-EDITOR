exports = {
    speed = { type = "int", default = 1, label = "Vitesse", min = 0, max = 4 },
}

function on_start()
    self:play_anim("moving")
end

function on_update()
    local body = self:physics_body()
    local fall = body.velocity.y
    self:follow_path(path:get("GuardRoute"), speed)
    body.velocity = vec2(0, fall)
    body:apply_velocity()
end
