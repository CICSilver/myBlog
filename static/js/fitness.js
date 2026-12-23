(function () {
    "use strict";

    // 动作的记法决定表格形态。录入时不选，跟着动作走。
    const KINDS = {
        深蹲: "bilateral", 分腿蹲: "unilateral", 单腿深蹲: "unilateral", 臀桥: "bilateral", 提踵: "bilateral", 哑铃摇摆: "bilateral", 罗马尼亚硬拉: "unilateral",
        弯举: "unilateral", 划船: "unilateral", 卧推: "unilateral", 上斜卧推: "unilateral", 抬腕: "unilateral",
        飞鸟: "unilateral", 反向飞鸟: "unilateral", 侧平举: "unilateral", 肩外旋: "unilateral",
        直臂上拉: "bilateral",
        俯卧撑: "bodyweight", 卷腹: "bodyweight",
        平板支撑: "static",
    };

    // RPE 说的是“还剩几次没做”，比“累不累”这种主观说法可判断。
    const RPE_HINTS = {
        1: "极轻 · 几乎不费力",
        2: "很轻 · 热身强度",
        3: "轻松 · 还能再做很多次",
        4: "偏轻 · 还能再做 6 次以上",
        5: "中等 · 还能再做 5～6 次",
        6: "稍累 · 还能再做 4 次",
        7: "有点吃力 · 还能再做 3 次",
        8: "吃力 · 还能再做 2 次",
        9: "很吃力 · 还能再做 1 次",
        10: "力竭 · 一次也加不动",
    };

    // 俯卧撑换个手距就是另一回事，所以做法记在每一组上。只有负重那档有重量。
    const VARIANTS = ["标准", "窄距", "钻石", "跪式", "负重"];
    const WEIGHTED = "负重";

    const REMOVE_BTN = '<button class="fit-set-remove" type="button" data-remove-set'
        + ' aria-label="删除这一组" title="删除这一组">×</button>';
    function noteInput(value) {
        return '<textarea class="fit-set-note" data-field="note" rows="1" maxlength="120"'
            + ' placeholder="这一组的备注" aria-label="这一组的备注">' + escapeHTML(value || "") + "</textarea>";
    }

    function escapeHTML(text) {
        return String(text).replace(/[&<>"']/g, function (ch) {
            return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch];
        });
    }
    const TRASH_SVG = '<svg class="diary-icon" viewBox="0 0 24 24" aria-hidden="true">'
        + '<path d="M3 6h18M8 6V4h8v2M19 6l-1 15H6L5 6M10 11v5M14 11v5"></path></svg>';

    function number(value) {
        const text = String(value == null ? "" : value).trim();
        if (!text) return null;
        const parsed = Number(text);
        return Number.isFinite(parsed) ? parsed : null;
    }

    function format(value) {
        if (value == null) return "—";
        return Number.isInteger(value) ? String(value) : value.toFixed(1);
    }

    // ---------------------------------------------------------------- 图表 ----
    (function chart() {
        const card = document.querySelector("[data-chart-card]");
        if (!card) return;

        card.querySelectorAll(".fit-chart-figure").forEach(function (figure) {
            const tip = figure.querySelector("[data-chart-tip]");
            const volume = tip.querySelector("[data-tip-vol]");
            const meta = tip.querySelector("[data-tip-meta]");

            figure.querySelectorAll(".fit-chart-hit").forEach(function (hit) {
                hit.addEventListener("mousemove", function (event) {
                    const empty = hit.dataset.vol === "—";
                    volume.textContent = empty ? "未训练" : hit.dataset.vol;
                    // 身体那张图一个读数就是一条说明，服务端已经拼好了。
                    meta.textContent = hit.dataset.meta || (empty
                        ? hit.dataset.date
                        : hit.dataset.date + " · " + hit.dataset.sets + " 组");
                    const box = figure.getBoundingClientRect();
                    const half = tip.offsetWidth / 2 + 4;
                    tip.style.left = Math.min(Math.max(event.clientX - box.left, half), box.width - half) + "px";
                    tip.style.top = Math.max(event.clientY - box.top - 12, tip.offsetHeight) + "px";
                    tip.classList.add("is-on");
                });
            });
            figure.addEventListener("mouseleave", function () { tip.classList.remove("is-on"); });
        });

        const keys = card.querySelectorAll("button.fit-chart-key");
        keys.forEach(function (key) {
            key.addEventListener("click", function () {
                const on = key.getAttribute("aria-pressed") === "true";
                const othersOn = Array.prototype.some.call(keys, function (other) {
                    return other !== key && other.getAttribute("aria-pressed") === "true";
                });
                if (on && !othersOn) return;  // 不留一张空图
                key.setAttribute("aria-pressed", on ? "false" : "true");
                card.classList.toggle("hide-" + key.dataset.series, on);
            });
        });

        // 训练量和身体数据换着看：标题、图、图例整块一起换。
        const switcher = card.querySelector("[data-chart-switch]");
        if (!switcher) return;
        const tabs = switcher.querySelectorAll("[data-chart-tab]");
        function show(name) {
            tabs.forEach(function (tab) {
                tab.setAttribute("aria-selected", String(tab.dataset.chartTab === name));
            });
            card.querySelectorAll("[data-chart-view], [data-chart-title]").forEach(function (block) {
                const owner = block.dataset.chartView || block.dataset.chartTitle;
                block.hidden = owner !== name;
            });
        }
        tabs.forEach(function (tab) {
            tab.addEventListener("click", function () { show(tab.dataset.chartTab); });
        });
    })();

    // ------------------------------------------------------------ 侧栏吸附 ----
    /* 侧栏比视口高，只写 top 的 sticky 会把它钉死在顶部，下半截要等主栏
       滚到底才露出来；把单块面板拎出来单独吸附，它又会浮在兄弟面板上面
       把它们“吃掉”。这里整列作为一个整体位移：

         向下滚 —— 跟着页面往上走，直到底边够到视口底部才停住；
         向上滚 —— 立刻松开往下走，直到顶边够到视口顶部才停住。

       也就是往哪个方向滚，就先把那个方向上的内容交出来。只维护一个量：
       内层相对外层顶部的偏移，钳在 [0, 外层高 - 内层高] 之间，保证它
       永远不会跑出自己那一列。 */
    (function stickySide() {
        const container = document.querySelector(".fit-side");
        const inner = document.querySelector(".fit-side-inner");
        if (!container || !inner) return;
        // 会随滚动方向改变位置的东西对一部分人来说是干扰；那就干脆不动，
        // 侧栏退化成普通内容，照样看得全。
        if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;

        const GAP = 16;
        let offset = 0;
        let lastY = window.scrollY;
        let queued = false;

        function apply() {
            queued = false;
            const y = window.scrollY;
            const delta = y - lastY;
            lastY = y;

            const room = container.offsetHeight - inner.offsetHeight;
            if (room <= 0) {          // 单栏布局或内容变短了
                inner.style.transform = "";
                offset = 0;
                return;
            }

            // 用外层量位置：内层带着 transform，它的 rect 会把偏移算进去。
            const containerTop = container.getBoundingClientRect().top + y;
            const natural = containerTop - y + offset;
            const height = inner.offsetHeight;
            let target;
            if (height + GAP * 2 <= window.innerHeight) {
                target = GAP;                                        // 装得下就钉顶
            } else if (delta > 0) {
                target = Math.max(natural, window.innerHeight - GAP - height);
            } else if (delta < 0) {
                target = Math.min(natural, GAP);
            } else {
                target = natural;
            }

            offset = Math.min(Math.max(offset + (target - natural), 0), room);
            inner.style.transform = offset ? "translate3d(0," + offset + "px,0)" : "";
        }

        function schedule() {
            if (queued) return;
            queued = true;
            window.requestAnimationFrame(apply);
        }

        window.addEventListener("scroll", schedule, { passive: true });
        window.addEventListener("resize", function () {
            offset = 0;
            inner.style.transform = "";
            lastY = window.scrollY;
            apply();
        });
        apply();
    })();

    // ---------------------------------------------------------------- 录入 ----
    const form = document.querySelector("[data-fitness-form]");
    if (!form) return;

    const stack = form.querySelector("[data-exercise-stack]");
    const addRow = form.querySelector("[data-add-row]");
    const status = form.querySelector("[data-fitness-status]");
    const submit = form.querySelector("[data-fitness-submit]");
    const saveState = form.querySelector("[data-save-state]");
    const rpeHint = form.querySelector("[data-rpe-hint]");
    const weightSteps = (form.dataset.weights || "").split(",").filter(Boolean);
    const angledMoves = (form.dataset.angled != null ? form.dataset.angled : "上斜卧推")
        .split(",")
        .filter(Boolean)
        .reduce(function (acc, name) {
            acc[name] = true;
            return acc;
        }, {});
    const parsedAngleSteps = (form.dataset.angles || "15,30,45,60")
        .split(",")
        .map(number)
        .filter(function (v) { return v != null; });
    const ANGLE_STEPS = parsedAngleSteps.length ? parsedAngleSteps : [15, 30, 45, 60];
    const DEFAULT_ANGLE = ANGLE_STEPS[0];

    function say(message, tone) {
        status.textContent = message || "";
        status.classList.toggle("is-error", tone === "error");
        status.classList.toggle("is-ok", tone === "ok");
    }

    function markDirty() {
        if (saveState) saveState.textContent = "未保存";
    }

    // 点击类的改动（加减组、切类型/RPE）也要落进草稿并触发自动保存。
    form.addEventListener("click", function (event) {
        // 草稿提示条上那两个按钮管的是草稿本身，不是表单内容。它们的处理
        // 跑在前面（目标阶段），这里再排一次写入的话，刚丢弃的草稿 600ms
        // 后又回来了。
        if (event.target.closest(".fit-draft-bar")) return;
        if (event.target.closest("[data-fitness-submit]")) return;
        if (event.target.closest("[data-repeat-last]")) {
            scheduleDraft();
            return;
        }
        if (event.target.closest("button")) {
            scheduleDraft();
            scheduleAutoSave();
        }
    });

    function activeValue(group) {
        const button = group && group.querySelector("button.is-active");
        return button ? button.dataset.value : null;
    }

    function pressGroup(group, button) {
        group.querySelectorAll("button").forEach(function (other) {
            other.classList.toggle("is-active", other === button);
            other.setAttribute("aria-pressed", String(other === button));
        });
    }

    // 一个动作的小计，改一个数字就重算，不用等保存。
    function refresh(card) {
        const kind = card.dataset.kind;
        const rows = card.querySelectorAll("[data-set]");
        let volume = 0, complete = true, left = 0, right = 0, seconds = 0;

        rows.forEach(function (row, index) {
            const indexCell = row.querySelector(".fit-set-index");
            if (indexCell) indexCell.textContent = String(index + 1);
            const field = function (name) {
                const input = row.querySelector('[data-field="' + name + '"]');
                return input ? number(input.value) : null;
            };
            if (kind === "static") {
                seconds += field("seconds") || 0;
                return;
            }
            if (kind === "bodyweight") {
                left += field("left") || 0;
                return;
            }

            const weight = field("weight");
            const l = field("left");
            const r = kind === "unilateral" ? field("right") : null;
            left += l || 0;
            right += r || 0;
            if (weight == null || (kind === "unilateral" ? (l == null && r == null) : l == null)) {
                complete = false;
                return;
            }
            volume += kind === "unilateral" ? weight * ((l || 0) + (r || 0)) : weight * l;
        });

        const summary = card.querySelector(".fit-exercise-sides");
        if (summary) {
            if (kind === "static") {
                summary.textContent = seconds + " 秒";
            } else if (kind === "unilateral") {
                const total = left + right;
                summary.textContent = "左 " + left + " · 右 " + right;
                summary.classList.toggle("is-off", total > 0 && Math.abs(left - right) * 200 / total >= 8);
            } else {
                summary.textContent = left + " 次";
            }
        }
        const volumeCell = card.querySelector("[data-exercise-volume]");
        if (volumeCell) {
            const noLoad = kind === "static" || kind === "bodyweight";
            volumeCell.textContent = (noLoad || !complete) ? "—" : (volume === 0 ? "自重" : format(volume) + " kg");
        }
    }

    function renumber() {
        stack.querySelectorAll(".fit-exercise").forEach(function (card, index) {
            const badge = card.querySelector(".fit-exercise-index");
            if (badge) badge.textContent = index < 9 ? "0" + (index + 1) : String(index + 1);
        });
    }

    function angleFieldHTML(angleValue) {
        const parsed = angleValue == null || angleValue === "" ? null : number(angleValue);
        let options = "";
        if (parsed == null) {
            options += '<option value="" selected>—°</option>';
        }
        ANGLE_STEPS.forEach(function (deg) {
            options += '<option value="' + deg + '"' + (parsed === deg ? " selected" : "") + ">"
                + deg + "°</option>";
        });
        if (parsed != null && ANGLE_STEPS.indexOf(parsed) < 0) {
            options += '<option value="' + parsed + '" selected>' + parsed + "°</option>";
        }
        return '<label class="fit-field is-angle"><select data-field="angle"'
            + ' aria-label="这一组的角度">' + options + "</select></label>";
    }

    function fieldHTML(kind, values, angled) {
        values = values || {};
        const box = function (name, placeholder, value, mode, list) {
            return '<label class="fit-field"><input data-field="' + name + '" placeholder="' + placeholder
                + '" inputmode="' + mode + '" value="' + (value == null ? "" : value) + '"'
                + (list ? ' list="fit-weight-steps"' : "") + ' aria-label="' + placeholder + '"></label>';
        };
        if (kind === "static") return box("seconds", "秒", values.seconds, "numeric");
        if (kind === "bodyweight") {
            const chosen = VARIANTS.indexOf(values.variant) >= 0 ? values.variant : VARIANTS[0];
            const options = VARIANTS.map(function (name) {
                return '<option value="' + name + '"' + (name === chosen ? " selected" : "") + ">"
                    + name + "</option>";
            }).join("");
            return box("left", "次", values.left, "numeric")
                + '<label class="fit-field is-variant"><select data-field="variant"'
                + ' aria-label="这一组的做法">' + options + "</select></label>"
                + '<label class="fit-field is-added"><input data-field="weight" placeholder="加重"'
                + ' inputmode="decimal" list="fit-weight-steps" aria-label="加了多少公斤" value="'
                + (chosen === WEIGHTED && values.weight != null ? values.weight : "") + '"></label>';
        }
        const angle = angled ? angleFieldHTML(values.angle) : "";
        const weight = box("weight", "kg", values.weight, "decimal", true);
        if (kind === "unilateral") {
            return angle + weight + box("left", "左", values.left, "numeric") + box("right", "右", values.right, "numeric");
        }
        return angle + weight + box("left", "次", values.left, "numeric");
    }

    function headHTML(kind, angled) {
        if (kind === "static") return "<span>组</span><span>时长<i>秒</i></span><span></span>";
        if (kind === "bodyweight") {
            return "<span>组</span><span>次数</span><span>做法</span>"
                + "<span>加重<i>kg</i></span><span></span>";
        }
        const angleHead = angled ? "<span>角度</span>" : "";
        if (kind === "unilateral") {
            return "<span>组</span>" + angleHead + "<span>重量<i>kg</i></span>"
                + '<span class="is-side">左<i>次</i></span><span class="is-side">右<i>次</i></span><span></span>';
        }
        return "<span>组</span>" + angleHead + "<span>重量<i>kg</i></span><span>次数</span><span></span>";
    }

    function setHTML(kind, values, angled) {
        values = values || {};
        const note = values.note || "";
        const weighted = kind === "bodyweight" && values.variant === WEIGHTED;
        return '<div class="fit-set' + (note ? " has-note" : "")
            + (weighted ? " is-weighted" : "") + '" data-set>'
            + '<span class="fit-set-index"></span>' + fieldHTML(kind, values, angled)
            + REMOVE_BTN + noteInput(note) + "</div>";
    }

    function addExercise(name, sets) {
        const kind = KINDS[name] || "bilateral";
        const angled = Boolean(angledMoves[name]);
        const card = document.createElement("article");
        card.className = "fit-exercise"
            + (kind === "unilateral" ? " is-unilateral"
                : kind === "static" ? " is-static"
                : kind === "bodyweight" ? " is-bodyweight" : "")
            + (angled ? " is-angled" : "");
        card.dataset.exercise = name;
        card.dataset.kind = kind;
        if (angled) card.dataset.angled = "1";
        const initialSets = sets && sets.length ? sets : [angled ? { angle: DEFAULT_ANGLE } : {}];
        const rows = initialSets
            .map(function (values) { return setHTML(kind, values, angled); }).join("");
        card.innerHTML =
            '<div class="fit-exercise-head"><span class="fit-exercise-index"></span><h3>' + name + "</h3>"
            + '<span class="fit-exercise-sides"></span>'
            + '<span class="fit-exercise-volume" data-exercise-volume>—</span>'
            + '<button class="fit-icon-button" type="button" data-remove-exercise aria-label="删除' + name + '">'
            + TRASH_SVG + "</button></div>"
            + '<div class="fit-sets" data-sets><div class="fit-set-head" aria-hidden="true">' + headHTML(kind, angled)
            + "</div>" + rows
            + '<button class="fit-ghost-button" type="button" data-add-set>+ 再加一组</button></div>';
        stack.appendChild(card);
        const chip = addRow.querySelector('[data-move="' + name + '"]');
        if (chip) chip.hidden = true;
        renumber();
        refresh(card);
        markDirty();
        return card;
    }

    // 按下去的一瞬间焦点会从输入框跳到按钮，那一行的空备注随即收起，底下的东西
    // 跟着往上跳——松手时点的已经不是原来那个按钮了，click 根本不发，得再点一次。
    // 这里的按钮都不需要焦点，索性别让它们抢：布局不动，一下就点到。
    form.addEventListener("mousedown", function (event) {
        if (event.target.closest("button")) event.preventDefault();
    });

    // 点击代理：动作卡是动态的，逐个绑监听会漏掉后加的。
    form.addEventListener("click", function (event) {
        const addSet = event.target.closest("[data-add-set]");
        if (addSet) {
            const card = addSet.closest(".fit-exercise");
            const angled = card.dataset.angled === "1" || Boolean(angledMoves[card.dataset.exercise]);
            const rows = card.querySelectorAll("[data-set]");
            const last = rows[rows.length - 1];
            const carry = {};
            if (last) {
                // 沿用上一组的重量与角度：健身房里单手操作，能少敲一个数是一个。
                const weight = last.querySelector('[data-field="weight"]');
                if (weight) carry.weight = weight.value;
                const angle = last.querySelector('[data-field="angle"]');
                if (angle && angle.value !== "") carry.angle = number(angle.value);
            }
            if (angled && carry.angle == null) carry.angle = DEFAULT_ANGLE;
            addSet.insertAdjacentHTML("beforebegin", setHTML(card.dataset.kind, carry, angled));
            refresh(card);
            markDirty();
            const next = card.querySelectorAll("[data-set]");
            const input = next[next.length - 1].querySelector("input:not([data-field='weight'])");
            if (input) input.focus();
            return;
        }
        const dropSet = event.target.closest("[data-remove-set]");
        if (dropSet) {
            const card = dropSet.closest(".fit-exercise");
            const row = dropSet.closest(".fit-set");
            if (card.querySelectorAll("[data-set]").length === 1) {
                // 最后一组删掉就等于删动作，那有专门的按钮，别在这儿留个空壳。
                say("这是最后一组；要去掉整个动作请用右上角的删除。", "error");
                return;
            }
            row.remove();
            refresh(card);
            markDirty();
            return;
        }
        const remove = event.target.closest("[data-remove-exercise]");
        if (remove) {
            const card = remove.closest(".fit-exercise");
            const chip = addRow.querySelector('[data-move="' + card.dataset.exercise + '"]');
            if (chip) chip.hidden = false;
            card.remove();
            renumber();
            markDirty();
            return;
        }
        const chip = event.target.closest("[data-move]");
        if (chip && addRow.contains(chip)) {
            addExercise(chip.dataset.move).scrollIntoView({ block: "nearest" });
            return;
        }
        const dayType = event.target.closest("[data-day-type] button");
        if (dayType) {
            pressGroup(form.querySelector("[data-day-type]"), dayType);
            markDirty();
            return;
        }
        const rpe = event.target.closest("[data-rpe] button");
        if (rpe) {
            pressGroup(form.querySelector("[data-rpe]"), rpe);
            rpeHint.textContent = RPE_HINTS[rpe.dataset.value] || "";
            markDirty();
        }
    });

    // 选了负重才露出重量框；换回别的做法，刚填的重量就不该留在那儿。
    // 普通训练输入框失焦确认后也像体重那样尽快自动保存。
    form.addEventListener("change", function (event) {
        if (event.target.dataset.bodyField) return;
        if (event.target.dataset.field === "variant") {
            const row = event.target.closest(".fit-set");
            const weighted = event.target.value === WEIGHTED;
            row.classList.toggle("is-weighted", weighted);
            const added = row.querySelector('.is-added [data-field="weight"]');
            if (added && !weighted) added.value = "";
            if (added && weighted) added.focus();
            const card = row.closest(".fit-exercise");
            if (card) refresh(card);
            markDirty();
            scheduleDraft();
            scheduleAutoSave();
            return;
        }
        if (event.target.matches("input, textarea, select")) {
            markDirty();
            scheduleDraft();
            scheduleAutoSave(350);
        }
    });

    // 备注框跟着内容长高，别让长备注藏在一行里。
    function growNote(note) {
        note.style.height = "auto";
        note.style.height = note.scrollHeight + "px";
    }

    form.addEventListener("input", function (event) {
        if (event.target.dataset.bodyField) return;
        if (event.target.dataset.field === "note") {
            // 整场备注也叫 note，但它不在任何一组里；没有行就只长高，别去摸 null。
            const row = event.target.closest(".fit-set");
            if (row) row.classList.toggle("has-note", !!event.target.value.trim());
            growNote(event.target);
        }
        const card = event.target.closest(".fit-exercise");
        if (card) refresh(card);
        markDirty();
        scheduleDraft();
        scheduleAutoSave();
    });

    // 重量档位：手头的哑铃就这几档，给个候选省得把 6.5 打成 65。
    if (weightSteps.length) {
        const list = document.createElement("datalist");
        list.id = "fit-weight-steps";
        list.innerHTML = weightSteps.map(function (step) {
            return '<option value="' + step + '"></option>';
        }).join("");
        form.appendChild(list);
        form.querySelectorAll('[data-field="weight"]').forEach(function (input) {
            input.setAttribute("list", "fit-weight-steps");
        });
    }

    form.querySelectorAll('[data-field="note"]').forEach(function (note) {
        if (note.value.trim()) growNote(note);
    });
    form.addEventListener("focusin", function (event) {
        if (event.target.dataset.field === "note") growNote(event.target);
    });

    const initialRpe = activeValue(form.querySelector("[data-rpe]"));
    if (initialRpe) rpeHint.textContent = RPE_HINTS[initialRpe] || "";
    stack.querySelectorAll(".fit-exercise").forEach(refresh);

    const repeat = form.querySelector("[data-repeat-last]");
    if (repeat) {
        repeat.addEventListener("click", function () {
            const previous = window.__fitnessLastSession;
            if (!previous || !previous.length) {
                say("还没有可以套用的上一次训练。", "error");
                return;
            }
            stack.replaceChildren();
            addRow.querySelectorAll("[data-move]").forEach(function (chip) { chip.hidden = false; });
            previous.forEach(function (item) {
                const angled = Boolean(angledMoves[item.name]);
                addExercise(item.name, item.sets.map(function (entry) {
                    const carried = { weight: entry.weight };  // 重量与角度沿用，次数当场填
                    if (entry.angle != null) carried.angle = entry.angle;
                    else if (angled) carried.angle = DEFAULT_ANGLE;
                    return carried;
                }));
            });
            say("已套用上次的动作，次数还要你自己填。", "ok");
        });
    }

    function collect() {
        const exercises = [];
        stack.querySelectorAll(".fit-exercise").forEach(function (card) {
            const kind = card.dataset.kind;
            const angled = card.dataset.angled === "1" || Boolean(angledMoves[card.dataset.exercise]);
            const sets = [];
            card.querySelectorAll("[data-set]").forEach(function (row) {
                const field = function (name) {
                    const input = row.querySelector('[data-field="' + name + '"]');
                    return input ? number(input.value) : null;
                };
                if (kind === "bodyweight") {
                    const reps = field("left");
                    if (reps != null) {
                        const repsNote = row.querySelector('[data-field="note"]');
                        const picker = row.querySelector('[data-field="variant"]');
                        const variant = picker ? picker.value : VARIANTS[0];
                        sets.push({
                            weight: variant === WEIGHTED ? field("weight") : null,
                            left: reps,
                            right: null,
                            variant: variant,
                            note: repsNote ? repsNote.value.trim() : "",
                        });
                    }
                    return;
                }
                if (kind === "static") {
                    const seconds = field("seconds");
                    if (seconds != null) {
                        const staticNote = row.querySelector('[data-field="note"]');
                        sets.push({
                            seconds: seconds,
                            note: staticNote ? staticNote.value.trim() : "",
                        });
                    }
                    return;
                }
                const noteInput = row.querySelector('[data-field="note"]');
                const note = noteInput ? noteInput.value.trim() : "";
                const entry = { weight: field("weight"), left: field("left"), note: note };
                entry.right = kind === "unilateral" ? field("right") : null;
                if (angled) entry.angle = field("angle");
                if (entry.weight == null && entry.left == null && entry.right == null && !note) return;
                sets.push(entry);
            });
            if (sets.length) exercises.push({ name: card.dataset.exercise, sets: sets });
        });
        const value = function (selector) {
            const input = form.querySelector(selector);
            return input ? number(input.value) : null;
        };
        // 组备注和整场备注共用 data-field；按 id 取，别让第一条组备注冒充这一场的总结。
        const note = form.querySelector("#fit-note");
        return {
            entry_date: form.dataset.entryDate,
            day_type: activeValue(form.querySelector("[data-day-type]")),
            exercises: exercises,
            rpe: number(activeValue(form.querySelector("[data-rpe]"))),
            weight_kg: value('[data-field="weight_kg"]'),
            waist_cm: value('[data-field="waist_cm"]'),
            note: note ? note.value : "",
        };
    }

    // -------------------------------------------------------- 草稿与自动保存 ----
    /* 训练记录和体重一样改动后自动落库，不再强依赖最后点一次“存入训练”。
       本地 localStorage 仅作断网/异常时的兜底草稿：
         每次编辑先排本地草稿（600ms），再排自动同步（900ms，失焦 350ms）；
         真正收到服务端 200 后才清除本地草稿并显示“已自动保存 HH:MM”；
         切后台或关闭页面时如果仍有未同步改动，用 keepalive 立刻冲刷一次。 */
    const DRAFT_KEY = "fitness-draft";
    const AUTO_SAVE_DELAY = 900;
    let draftTimer = null;
    let autoSaveTimer = null;
    let saving = false;
    let rerunAfterSave = false;
    let lastKeepaliveSignature = "";

    function workoutSignature(payload) {
        return JSON.stringify({
            entry_date: payload.entry_date,
            day_type: payload.day_type,
            exercises: payload.exercises,
            rpe: payload.rpe,
            note: payload.note,
        });
    }

    function isIntegerInRange(value, min, max) {
        return value != null && Number.isInteger(value) && value >= min && value <= max;
    }

    function canAutoSave(payload) {
        if (!payload) return false;
        if (payload.rpe != null && !isIntegerInRange(payload.rpe, 1, 10)) return false;
        if (payload.day_type === "休息") {
            return payload.exercises.length === 0;
        }
        if (!payload.exercises.length) return false;
        return payload.exercises.every(function (exercise) {
            const kind = KINDS[exercise.name];
            if (!kind || !exercise.sets || !exercise.sets.length) return false;
            return exercise.sets.every(function (set) {
                if (kind === "static") {
                    return isIntegerInRange(set.seconds, 1, 3600);
                }
                if (kind === "bodyweight") {
                    if (!isIntegerInRange(set.left, 1, 500)) return false;
                    if (set.variant === WEIGHTED) {
                        return set.weight != null && set.weight >= 0.5 && set.weight <= 200;
                    }
                    return true;
                }
                if (set.weight != null && (set.weight < 0 || set.weight > 200)) return false;
                if (set.left != null && !isIntegerInRange(set.left, 1, 500)) return false;
                if (set.right != null && !isIntegerInRange(set.right, 1, 500)) return false;
                if (set.angle != null && !isIntegerInRange(set.angle, 5, 85)) return false;
                return set.weight != null || set.left != null || set.right != null || !!set.note;
            });
        });
    }

    function buildAutoSavePayload(payload) {
        // 体重和腰围已有独立自动保存接口；自动存训练时跳过尚未输完的越界身体数字，
        // 避免把正在修改的体重半成品带进去导致整次训练被后端 400 拦下。
        const copy = Object.assign({}, payload);
        if (copy.weight_kg != null && (copy.weight_kg < 20 || copy.weight_kg > 300)) {
            copy.weight_kg = null;
        }
        if (copy.waist_cm != null && (copy.waist_cm < 30 || copy.waist_cm > 200)) {
            copy.waist_cm = null;
        }
        return copy;
    }

    let lastSyncedSignature = form.dataset.saved === "1" ? workoutSignature(collect()) : "";

    function readRawDraft() {
        try {
            const raw = localStorage.getItem(DRAFT_KEY);
            if (!raw) return null;
            const draft = JSON.parse(raw);
            return draft && typeof draft === "object" ? draft : null;
        } catch (error) {
            return null;
        }
    }

    function readDraft() {
        const draft = readRawDraft();
        // 隔天的草稿不自动填进今天的表单，由 restoreDraft 单独提示。
        return draft && draft.entry_date === form.dataset.entryDate ? draft : null;
    }

    function writeDraft() {
        try {
            const payload = collect();
            payload.saved_at = Date.now();
            localStorage.setItem(DRAFT_KEY, JSON.stringify(payload));
            if (saveState && !saving) {
                const sig = workoutSignature(payload);
                if (sig !== lastSyncedSignature) {
                    saveState.textContent = canAutoSave(payload)
                        ? "等待自动保存…"
                        : "未保存（仅本地草稿）";
                }
            }
        } catch (error) {
            // 无痕模式、存储配额满——存不下就算了，不该拦着人继续录入。
        }
    }

    function dropDraft() {
        // 先把待写的那次掐掉。点"丢弃"、点"保存"都是点按钮，按钮一律排一次
        // 草稿；不取消的话 600ms 后它又把刚删掉的草稿原样写回来。
        window.clearTimeout(draftTimer);
        window.clearTimeout(autoSaveTimer);
        try { localStorage.removeItem(DRAFT_KEY); } catch (error) { /* 同上 */ }
    }

    function clock(stamp) {
        const when = new Date(stamp);
        return String(when.getHours()).padStart(2, "0") + ":"
            + String(when.getMinutes()).padStart(2, "0");
    }

    function scheduleDraft() {
        lastKeepaliveSignature = "";
        window.clearTimeout(draftTimer);
        draftTimer = window.setTimeout(writeDraft, 600);
    }

    function scheduleAutoSave(delay) {
        lastKeepaliveSignature = "";
        window.clearTimeout(autoSaveTimer);
        autoSaveTimer = window.setTimeout(function () {
            saveWorkout({ manual: false });
        }, typeof delay === "number" ? delay : AUTO_SAVE_DELAY);
    }

    function applyDraft(draft) {
        const dayGroup = form.querySelector("[data-day-type]");
        const dayButton = dayGroup && dayGroup.querySelector('[data-value="' + draft.day_type + '"]');
        if (dayButton) pressGroup(dayGroup, dayButton);

        stack.replaceChildren();
        addRow.querySelectorAll("[data-move]").forEach(function (chip) { chip.hidden = false; });
        (draft.exercises || []).forEach(function (item) { addExercise(item.name, item.sets); });

        const fill = function (selector, value) {
            const input = form.querySelector(selector);
            if (input) input.value = value == null ? "" : value;
        };
        fill('[data-field="weight_kg"]', draft.weight_kg);
        fill('[data-field="waist_cm"]', draft.waist_cm);
        const note = form.querySelector("#fit-note");
        if (note) note.value = draft.note || "";

        const rpeGroup = form.querySelector("[data-rpe]");
        const rpeButton = rpeGroup && draft.rpe
            && rpeGroup.querySelector('[data-value="' + draft.rpe + '"]');
        if (rpeButton) {
            pressGroup(rpeGroup, rpeButton);
            rpeHint.textContent = RPE_HINTS[draft.rpe] || "";
        }
        form.querySelectorAll('[data-field="note"]').forEach(function (field) {
            if (field.value.trim()) growNote(field);
        });
    }

    (function restoreDraft() {
        const draft = readDraft();
        if (!draft) {
            // 如果留着前几天没同步上去的草稿，显式提醒出来，不再默默吞掉。
            const stale = readRawDraft();
            if (stale && stale.entry_date && stale.entry_date !== form.dataset.entryDate
                && Array.isArray(stale.exercises) && stale.exercises.length) {
                const names = stale.exercises.map(function (item) { return item.name; }).join("、");
                const bar = document.createElement("div");
                bar.className = "fit-draft-bar";
                bar.innerHTML = "<span>发现一份 " + escapeHTML(stale.entry_date)
                    + " 未同步的本地草稿（" + escapeHTML(names) + "），因已跨天未自动落库。</span>"
                    + '<button type="button" data-draft-copy>复制草稿</button>'
                    + '<button type="button" data-draft-discard>丢弃</button>';
                form.insertBefore(bar, form.firstElementChild.nextSibling);
                bar.querySelector("[data-draft-copy]").addEventListener("click", function () {
                    const text = JSON.stringify(stale, null, 2);
                    if (navigator.clipboard && navigator.clipboard.writeText) {
                        navigator.clipboard.writeText(text).then(function () {
                            say("已复制 " + stale.entry_date + " 的本地草稿。", "ok");
                        }).catch(function () {
                            say("复制失败，请稍后重试。", "error");
                        });
                    } else {
                        say("当前浏览器不支持一键复制。", "error");
                    }
                });
                bar.querySelector("[data-draft-discard]").addEventListener("click", function () {
                    dropDraft();
                    bar.remove();
                    say("过期草稿已丢弃。");
                });
            }
            return;
        }
        const alreadySaved = form.dataset.saved === "1";
        if (!alreadySaved) {
            applyDraft(draft);
            say("已恢复 " + clock(draft.saved_at) + " 的未同步草稿，正在自动保存…");
            scheduleAutoSave(400);
            return;
        }
        // 服务端已有记录：给个选择，不擅自覆盖。
        const bar = document.createElement("div");
        bar.className = "fit-draft-bar";
        bar.innerHTML = '<span>有一份 ' + clock(draft.saved_at)
            + ' 的未同步草稿，和已存的记录不一定一致。</span>'
            + '<button type="button" data-draft-restore>恢复草稿</button>'
            + '<button type="button" data-draft-discard>丢弃</button>';
        form.insertBefore(bar, form.firstElementChild.nextSibling);
        bar.querySelector("[data-draft-restore]").addEventListener("click", function () {
            applyDraft(draft);
            bar.remove();
            say("已恢复草稿，正在自动同步…");
            scheduleAutoSave(400);
        });
        bar.querySelector("[data-draft-discard]").addEventListener("click", function () {
            dropDraft();
            bar.remove();
            say("草稿已丢弃。");
        });
    })();

    // ------------------------------------------------------ 身体数据直存 ----
    /* 体重是早上称的，腰围是偶尔量的，训练是晚上练的。这些数字量出来就已经
       是定数，不是半成品，所以不走草稿：改一下就直接落进 body_metrics，
       不用先凑出一次完整的训练，换台设备打开也还在。 */
    (function bodyMetrics() {
        const inputs = form.querySelectorAll("[data-body-field]");
        if (!inputs.length) return;
        const LABELS = { weight_kg: ["体重", "kg"], waist_cm: ["腰围", "cm"] };

        inputs.forEach(function (input) {
            let lastSent = input.value.trim();
            input.addEventListener("change", async function () {
                const value = input.value.trim();
                if (value === lastSent) return;
                if (!value) { lastSent = value; return; }   // 留空就是没量，不是要清掉
                const field = input.dataset.bodyField;
                const label = LABELS[field] || [field, ""];
                const body = {};
                body[field] = number(value);
                try {
                    const response = await fetch("/fitness/body", {
                        method: "POST",
                        headers: {
                            "Content-Type": "application/json",
                            "X-CSRF-Token": window.BLOG_CSRF_TOKEN || "",
                        },
                        body: JSON.stringify(body),
                    });
                    const result = await response.json().catch(function () { return {}; });
                    if (!response.ok) throw new Error(result.message || label[0] + "没记上。");
                    lastSent = value;
                    say(label[0] + " " + value + " " + label[1] + " 已单独记下，不用等训练保存。", "ok");
                } catch (error) {
                    say(error.message, "error");
                }
            });
        });
    })();

    submit.addEventListener("click", function () {
        window.clearTimeout(autoSaveTimer);
        saveWorkout({ manual: true });
    });

    function flushBeforeLeave() {
        window.clearTimeout(autoSaveTimer);
        const payload = collect();
        const sig = workoutSignature(payload);
        if (sig === lastSyncedSignature || sig === lastKeepaliveSignature) return;
        writeDraft();
        if (!canAutoSave(payload)) return;
        lastKeepaliveSignature = sig;
        saveWorkout({ manual: false, keepalive: true });
    }

    document.addEventListener("visibilitychange", function () {
        if (document.visibilityState === "hidden") flushBeforeLeave();
    });
    window.addEventListener("pagehide", flushBeforeLeave);

    async function saveWorkout(options) {
        const manual = Boolean(options && options.manual);
        const keepalive = Boolean(options && options.keepalive);

        if (saving && !keepalive) {
            rerunAfterSave = true;
            return;
        }

        const payload = collect();
        const sig = workoutSignature(payload);

        if (manual) {
            if (!payload.exercises.length && payload.day_type !== "休息") {
                say("至少记一个动作。", "error");
                return;
            }
        } else {
            if (sig === lastSyncedSignature) {
                if (form.dataset.saved === "1") {
                    dropDraft();
                    if (saveState && saveState.textContent === "未保存") {
                        saveState.textContent = "已保存";
                    }
                }
                return;
            }
            if (!canAutoSave(payload)) return;
        }

        const bodyPayload = manual ? payload : buildAutoSavePayload(payload);
        saving = true;
        if (manual) {
            submit.disabled = true;
            say("正在保存…");
        }
        if (saveState) saveState.textContent = "保存中…";

        try {
            const response = await fetch(form.dataset.endpoint, {
                method: "POST",
                keepalive: keepalive,
                headers: {
                    "Content-Type": "application/json",
                    "X-CSRF-Token": window.BLOG_CSRF_TOKEN || "",
                },
                body: JSON.stringify(bodyPayload),
            });
            const result = await response.json().catch(function () { return {}; });
            if (!response.ok) throw new Error(result.message || "保存失败，请再试一次。");

            lastSyncedSignature = sig;
            form.dataset.saved = "1";
            submit.textContent = "更新训练";

            const partial = result.totals && result.totals.partial;
            const nowText = clock(Date.now());
            const latestSig = workoutSignature(collect());
            if (latestSig !== sig) {
                // 请求返回前表单又有了新改动：保留新草稿并马上补同步。
                rerunAfterSave = true;
                if (saveState) saveState.textContent = "等待自动保存…";
            } else {
                // 存进去了，草稿就没有意义了；留着它下次进来会弹"有一份未同步草稿"。
                dropDraft();
                if (saveState) {
                    saveState.textContent = (manual ? "已保存 " : "已自动保存 ") + nowText;
                }
                if (manual) {
                    say((result.message || "已保存。")
                        + (partial ? " 有组没填完，今天的容量算不出来。" : ""), partial ? "error" : "ok");
                } else {
                    say("训练已自动保存（" + nowText + "）"
                        + (partial ? "，有组还没填完次数。" : "。"), "ok");
                }
            }
        } catch (error) {
            writeDraft();
            if (saveState) saveState.textContent = "保存失败（已留本地草稿）";
            say((error.message || "保存失败")
                + (manual ? "" : "，已暂存本地草稿，可稍后重试或点右侧按钮保存。"), "error");
        } finally {
            saving = false;
            if (manual) submit.disabled = false;
            if (rerunAfterSave) {
                rerunAfterSave = false;
                scheduleAutoSave(300);
            }
        }
    }
})();
