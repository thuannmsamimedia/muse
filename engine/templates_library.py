from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class SceneBlueprint:
    scene_order: int
    prompt_template: str
    narration_template: str
    shot_size: str = "medium"
    camera_motion: str = "dolly_in"
    lens: str = "anamorphic_35mm"
    lighting: str = "studio_commercial"
    sfx_tag: str = "none"
    is_broll: bool = False


@dataclass
class CommercialTemplate:
    template_id: str
    title: str
    category: str
    description: str
    default_mode: str = "chain"
    scenes: list[SceneBlueprint] = field(default_factory=list)


COMMERCIAL_TEMPLATES: list[CommercialTemplate] = [
    CommercialTemplate(
        template_id="affiliate_5scene",
        title="1. TikTok Shop Affiliate — Review Sản Phẩm 5 Cảnh Chốt Đơn",
        category="E-Commerce / Affiliate",
        description="Cấu trúc vàng 5 cảnh: Hook nỗi đau -> Lên hình sản phẩm -> Cận chất liệu B-Roll -> Trải nghiệm thật -> Kêu gọi bấm giỏ hàng.",
        scenes=[
            SceneBlueprint(1, "{char} looking surprised while holding {product} in modern apartment", "Bạn sẽ không tin món đồ nhỏ như {subject} lại thay đổi hoàn toàn thói quen mỗi ngày!", "closeup", "dolly_in", "portrait_85mm", "daylight_airy", "whoosh", False),
            SceneBlueprint(2, "hero product showcase of {product} rotating on marble table, {env}", "Đây chính là {subject} với thiết kế tinh xảo và độ hoàn thiện cực kỳ cao cấp.", "extreme_closeup", "orbit_360", "macro_probe", "studio_commercial", "shimmer", True),
            SceneBlueprint(3, "{char} demonstrating {product} effortlessly with a warm confident smile", "Điểm ăn tiền nhất của {subject} là dùng siêu tiện, tiết kiệm một nửa thời gian so với cách cũ.", "medium", "tracking_follow", "portrait_85mm", "daylight_airy", "none", False),
            SceneBlueprint(4, "macro detail shot of {product} texture and glowing highlights in {env}", "Từng chi tiết nhỏ đều chắc chắn, bền bỉ vượt xa tầm giá hiện tại.", "extreme_closeup", "dolly_in", "macro_probe", "studio_commercial", "shimmer", True),
            SceneBlueprint(5, "{char} holding {product} pointing cheerfully toward bottom left shopping cart", "Ưu đãi hôm nay số lượng có hạn, bấm ngay vào giỏ hàng góc trái màn hình nhé!", "medium", "static_tripod", "portrait_85mm", "golden_hour", "whoosh", False),
        ],
    ),
    CommercialTemplate(
        template_id="skincare_luxury",
        title="2. Mỹ Phẩm & Skincare — Biến Hình Làn Da Căng Bóng",
        category="Beauty / Cosmetics",
        description="Quảng cáo serum, kem dưỡng với cảnh B-Roll giọt tinh chất macro đan xen gương mặt rạng rỡ.",
        scenes=[
            SceneBlueprint(1, "{char} gently touching cheek in sunlit vanity mirror, morning routine", "Bí quyết để làn da luôn căng mọng rạng rỡ suốt cả ngày dài bận rộn.", "closeup", "dolly_in", "portrait_85mm", "daylight_airy", "shimmer", False),
            SceneBlueprint(2, "crystal glass dropper releasing glowing serum droplet onto {product}, water ripples", "Tinh chất {subject} thẩm thấu tức thì ngay khi chạm vào bề mặt da.", "extreme_closeup", "static_tripod", "macro_probe", "studio_commercial", "water_drop", True),
            SceneBlueprint(3, "{char} applying {product} with radiant dewy skin glow in {env}", "Không hề bết dính, cấp ẩm sâu và giữ nền trang điểm mịn màng suốt mười hai tiếng.", "closeup", "orbit_360", "portrait_85mm", "golden_hour", "none", False),
            SceneBlueprint(4, "{product} bottle standing beside white orchids in {env}, luxury editorial", "Đầu tư cho làn da cùng {subject} ngay hôm nay để thấy sự khác biệt.", "medium", "pull_back", "anamorphic_35mm", "golden_hour", "shimmer", True),
        ],
    ),
    CommercialTemplate(
        template_id="fashion_lookbook",
        title="3. Thời Trang Streetwear / Lookbook Điện Ảnh",
        category="Fashion / Apparel",
        description="Trình diễn outfit đường phố với chuyển động camera Gimbal, Orbit 360° và cận vải.",
        scenes=[
            SceneBlueprint(1, "{char} wearing {product} walking confidently down upscale boulevard in {env}", "Xuống phố cực cuốn cùng bộ sưu tập {subject} mới nhất mùa này.", "wide", "tracking_follow", "anamorphic_35mm", "golden_hour", "city_ambience", False),
            SceneBlueprint(2, "detailed fabric texture and stitching of {product} moving gently in breeze", "Chất vải cao cấp đứng phom chuẩn chỉnh, thoáng mát trong mọi chuyển động.", "extreme_closeup", "dolly_in", "macro_probe", "golden_hour", "wind_soft", True),
            SceneBlueprint(3, "{char} in {product} turning toward camera in slow motion, golden rim light", "Phối đồ linh hoạt từ đi làm đến dạo phố cuối tuần đều nổi bật.", "three_quarter", "orbit_360", "portrait_85mm", "golden_hour", "whoosh", False),
        ],
    ),
    CommercialTemplate(
        template_id="cyberpunk_shortfilm",
        title="4. Phim Ngắn Hành Động Cyberpunk Neon (Auto-Chain)",
        category="Storytelling / Short Film",
        description="Chuỗi 4 cảnh nối mượt trong mưa đêm Singapore với hiệu ứng âm thanh mưa & tàu điện.",
        scenes=[
            SceneBlueprint(1, "{char} stepping into rain-soaked neon alley in {env}, hologram reflections", "Giữa cơn mưa đêm rực ánh đèn neon, tín hiệu mật cuối cùng vừa được kích hoạt.", "wide", "dolly_in", "anamorphic_35mm", "cyberpunk_neon", "rain_neon", False),
            SceneBlueprint(2, "{char} inspecting glowing data device {product}, rain droplets on visor", "Mọi manh mối đều dẫn về thiết bị giải mã {subject} đang phát sáng trên tay.", "closeup", "orbit_360", "anamorphic_35mm", "cyberpunk_neon", "cyber_hum", False),
            SceneBlueprint(3, "futuristic monorail speeding past glass skyscrapers in {env} at midnight", "Thời gian chỉ còn tính bằng phút trước khi hệ thống trung tâm đóng cửa.", "wide", "whip_pan", "ultrawide_16mm", "cyberpunk_neon", "whoosh", True),
            SceneBlueprint(4, "{char} standing on rooftop edge overlooking neon skyline holding {product}", "Và cuộc rượt đuổi xuyên màn đêm bây giờ mới thực sự bắt đầu.", "wide", "crane_up", "anamorphic_35mm", "cyberpunk_neon", "rain_neon", False),
        ],
    ),
    CommercialTemplate(
        template_id="fnb_cafe_review",
        title="5. Review Quán Cafe / Đồ Ăn & Thức Uống (F&B)",
        category="F&B / Lifestyle",
        description="Góc quay quyến rũ khói bốc, rót đồ uống slow-motion và không gian quán chill.",
        scenes=[
            SceneBlueprint(1, "sunlight streaming into cozy artisan cafe {env}, warm inviting atmosphere", "Tìm thấy một góc trốn phố bình yên cực chill mà bạn nhất định phải ghé.", "wide", "dolly_in", "vintage_cooke", "golden_hour", "city_ambience", True),
            SceneBlueprint(2, "barista pouring silky milk into iced espresso {product}, swirling crema macro", "Ly {subject} thơm lừng được pha thủ công tỉ mỉ từ hạt rang mới mỗi sáng.", "extreme_closeup", "static_tripod", "macro_probe", "golden_hour", "water_drop", True),
            SceneBlueprint(3, "{char} taking a sip of {product} by window in {env}, relaxed happy expression", "Vị đậm đà béo nhẹ, ngồi nhâm nhi đọc sách cả buổi chiều không muốn về.", "medium", "dolly_in", "portrait_85mm", "golden_hour", "none", False),
        ],
    ),
    CommercialTemplate(
        template_id="realestate_luxury",
        title="6. Bất Động Sản & Nội Thất Penthouse Cao Cấp",
        category="Real Estate",
        description="Flycam FPV lướt qua phòng khách thông tầng, bếp đảo đá tự nhiên và ban công hoàng hôn.",
        scenes=[
            SceneBlueprint(1, "FPV drone gliding into double-height luxury living room {env}, floor-to-ceiling glass", "Chào mừng bạn bước vào không gian sống đẳng cấp bậc nhất với tầm nhìn toàn cảnh thành phố.", "wide", "fpv_drone", "ultrawide_16mm", "golden_hour", "whoosh", True),
            SceneBlueprint(2, "{char} walking gracefully across marble kitchen island in {env}", "Thiết kế mở đón trọn ánh sáng tự nhiên cùng nội thất nhập khẩu tinh tế.", "medium", "tracking_follow", "anamorphic_35mm", "golden_hour", "none", False),
            SceneBlueprint(3, "panoramic sunset terrace view from {env} overlooking skyline infinity pool", "Liên hệ ngay hôm nay để trải nghiệm trực tiếp căn hộ mẫu đặc biệt này.", "wide", "crane_up", "ultrawide_16mm", "golden_hour", "wind_soft", True),
        ],
    ),
    CommercialTemplate(
        template_id="tech_unboxing",
        title="7. Mở Hộp & Đánh Giá Đồ Công Nghệ / Gadget",
        category="Tech / Gadgets",
        description="Cận cảnh mở hộp sắc nét, xoay 360 độ chi tiết kim loại và demo tính năng thực tế.",
        scenes=[
            SceneBlueprint(1, "{char} unboxing sleek matte black package of {product} on RGB desk {env}", "Trên tay siêu phẩm công nghệ {subject} đang gây sốt cộng đồng tuần qua.", "medium", "dolly_in", "anamorphic_35mm", "cyberpunk_neon", "whoosh", False),
            SceneBlueprint(2, "360 orbit macro shot of {product} metallic finish and glowing LED indicator", "Hoàn thiện nhôm nguyên khối sắc sảo từng góc cạnh, cầm lên đầm tay khác biệt hẳn.", "extreme_closeup", "orbit_360", "macro_probe", "studio_commercial", "cyber_hum", True),
            SceneBlueprint(3, "{char} testing {product} smoothly at workstation {env}, impressed reaction", "Hiệu năng thực tế vượt mong đợi, xứng đáng là món nâng cấp đáng tiền nhất năm nay.", "medium", "tracking_follow", "portrait_85mm", "studio_commercial", "none", False),
        ],
    ),
    CommercialTemplate(
        template_id="ai_news_anchor",
        title="8. Bản Tin Công Nghệ & Tài Chính (MC Dẫn Chuyện + B-Roll)",
        category="News / Media",
        description="MC nhìn thẳng ống kính dẫn bản tin (hỗ trợ bật Lip-Sync [15]) đan xen B-Roll đồ họa.",
        scenes=[
            SceneBlueprint(1, "{char} news presenter speaking directly to camera in modern broadcast studio {env}", "Điểm nóng hôm nay: {subject} đang tạo ra bước ngoặt mới trên toàn thị trường.", "medium", "static_tripod", "portrait_85mm", "studio_commercial", "whoosh", False),
            SceneBlueprint(2, "futuristic data visualization hologram of {product} floating in {env}", "Các số liệu mới nhất cho thấy tốc độ tăng trưởng vượt mọi dự báo trước đó.", "wide", "orbit_360", "anamorphic_35mm", "cyberpunk_neon", "cyber_hum", True),
            SceneBlueprint(3, "{char} presenter concluding broadcast with confident nod in {env}", "Theo dõi kênh ngay để không bỏ lỡ những cập nhật quan trọng nhất mỗi ngày.", "closeup", "dolly_in", "portrait_85mm", "studio_commercial", "none", False),
        ],
    ),
    CommercialTemplate(
        template_id="perfume_cinema",
        title="9. Quảng Cáo Nước Hoa & Trang Sức Sang Trọng",
        category="Luxury / Fragrance",
        description="Ánh sáng Chiaroscuro huyền bí, sương mù hương thơm và cận cảnh chai pha lê.",
        scenes=[
            SceneBlueprint(1, "luxury crystal bottle {product} emerging from golden mist on black obsidian stone", "Mỗi tầng hương của {subject} là một dấu ấn quyến rũ không thể trộn lẫn.", "extreme_closeup", "dolly_in", "macro_probe", "moody_noir", "shimmer", True),
            SceneBlueprint(2, "{char} in evening attire turning slowly in candlelit hall {env}, captivating gaze", "Lưu hương bền bỉ suốt đêm dài, đánh thức mọi giác quan ngay khoảnh khắc lướt qua.", "closeup", "orbit_360", "vintage_cooke", "moody_noir", "wind_soft", False),
            SceneBlueprint(3, "fine mist spraying from {product} catching golden backlight in slow motion", "Khẳng định phong cách riêng của bạn cùng {subject}.", "extreme_closeup", "pull_back", "macro_probe", "golden_hour", "shimmer", True),
        ],
    ),
    CommercialTemplate(
        template_id="travel_vlog",
        title="10. Du Lịch Khám Phá & Check-in Điểm Đến",
        category="Travel / Vlog",
        description="Cú máy bay mở rộng hùng vĩ kết hợp nhân vật trải nghiệm thực tế sinh động.",
        scenes=[
            SceneBlueprint(1, "sweeping aerial view of breathtaking destination {env} at sunrise", "Nếu đang cần nạp lại năng lượng thì {subject} chính là thiên đường dành cho bạn.", "overhead", "fpv_drone", "ultrawide_16mm", "golden_hour", "wind_soft", True),
            SceneBlueprint(2, "{char} walking along scenic pathway in {env} smiling back at camera", "Không khí trong lành, góc nào giơ máy lên cũng có ngay bức ảnh đẹp như tranh.", "medium", "tracking_follow", "anamorphic_35mm", "golden_hour", "none", False),
            SceneBlueprint(3, "{char} enjoying sunset panorama at {env} with arms wide open", "Lưu ngay lịch trình này lại cho chuyến đi sắp tới của bạn nhé!", "wide", "crane_up", "ultrawide_16mm", "golden_hour", "wind_soft", False),
        ],
    ),
    CommercialTemplate(
        template_id="anime_3d_story",
        title="11. Hoạt Hình 3D Pixar / Anime Kể Chuyện Bài Học Cuộc Sống",
        category="Animation / Kids & Story",
        description="Phong cách 3D ấm áp đồng nhất nhân vật cho kênh YouTube Shorts / TikTok kể chuyện.",
        scenes=[
            SceneBlueprint(1, "stylized 3D animated character {char} discovering glowing magical {product} in enchanted forest {env}", "Ngày xửa ngày xưa, có một bí mật nhỏ về {subject} mà ít ai từng nghe kể.", "wide", "dolly_in", "vintage_cooke", "golden_hour", "shimmer", False),
            SceneBlueprint(2, "3D animated close-up of {char} eyes sparkling while holding {product}", "Chỉ cần giữ vững niềm tin và lòng kiên trì, điều kỳ diệu sẽ tự khắc hé mở.", "closeup", "orbit_360", "portrait_85mm", "golden_hour", "shimmer", False),
            SceneBlueprint(3, "3D animated {char} waving happily under starry sky in {env}", "Chúc bạn một ngày thật nhiều niềm vui và hẹn gặp lại ở câu chuyện tiếp theo!", "medium", "crane_up", "anamorphic_35mm", "golden_hour", "wind_soft", False),
        ],
    ),
    CommercialTemplate(
        template_id="edu_tips_30s",
        title="12. Kênh Mẹo Hay / Giáo Dục 30 Giây (Giữ Chân Người Xem)",
        category="Education / Tips",
        description="Nhịp cắt nhanh 3 cảnh rõ ràng: Sai lầm phổ biến -> Cách làm đúng -> Tổng kết lưu video.",
        scenes=[
            SceneBlueprint(1, "{char} shaking head at cluttered desk before introducing {product} in {env}", "Chín mươi phần trăm mọi người vẫn đang mất hàng giờ mỗi ngày vì chưa biết mẹo {subject} này.", "medium", "dolly_in", "portrait_85mm", "studio_commercial", "whoosh", False),
            SceneBlueprint(2, "clear close-up demonstration of {product} working cleanly in {env}", "Chỉ với ba bước cực gọn cùng {subject}, mọi thứ được xử lý sạch sẽ trong tích tắc.", "closeup", "static_tripod", "macro_probe", "studio_commercial", "shimmer", True),
            SceneBlueprint(3, "{char} giving thumbs up in {env}, clean bright background", "Bấm lưu video ngay để áp dụng khi cần và chia sẻ cho bạn bè cùng biết nhé!", "medium", "pull_back", "portrait_85mm", "daylight_airy", "whoosh", False),
        ],
    ),
    CommercialTemplate(
        template_id="short_drama_cliffhanger",
        title="13. Phim Ngắn Dọc Drama (Hook 3 Giây + Cao Trào + Cliffhanger)",
        category="Short Drama / Viral",
        description="Chuẩn awesome-short-drama-skills: Mở màn xung đột trực diện -> Cận mắt đối chất -> Vật chứng đảo ngược -> Kết lửng tập sau.",
        scenes=[
            SceneBlueprint(1, "dramatic close-up of {char} freezing at doorway in {env}, eyes locking onto camera in shock", "Không ai ngờ khoảnh khắc cánh cửa mở ra lại phơi bày toàn bộ sự thật về {subject}!", "closeup", "dolly_in", "portrait_85mm", "moody_noir", "whoosh", False),
            SceneBlueprint(2, "extreme close-up of trembling hand placing {product} onto polished table under sharp rim light in {env}", "Bằng chứng quan trọng nhất đã nằm ngay trước mắt, không còn đường chối cãi.", "extreme_closeup", "static_tripod", "macro_probe", "moody_noir", "cyber_hum", True),
            SceneBlueprint(3, "{char} stepping forward calmly with poised expression in {env}, dramatic shadow split across face", "Nhưng người thực sự nắm quyền xoay chuyển ván cờ này vẫn chưa xuất hiện.", "medium", "tracking_follow", "anamorphic_35mm", "moody_noir", "none", False),
            SceneBlueprint(4, "{char} turning away at glass window overlooking night city {env}, silhouette cliffhanger hold", "Đón xem tập tiếp theo để biết quyết định cuối cùng sẽ đi về đâu!", "wide", "pull_back", "anamorphic_35mm", "cyberpunk_neon", "rain_neon", False),
        ],
    ),
    CommercialTemplate(
        template_id="mxshell_armor_transform",
        title="14. Biến Hình Chiến Giáp / Năng Lượng 15 Giây (Chuẩn 5 Tầng Mx-Shell)",
        category="Sci-Fi / Action",
        description="Chuẩn jnMetaCode/ai-shortfilm-prompts: Mở ánh mắt tĩnh -> Hạt năng lượng bùng phát -> Giáp cơ khí khóa khớp -> Thế đứng hùng vĩ.",
        scenes=[
            SceneBlueprint(1, "{char} standing in wind-swept ruins {env}, eyes snapping open with faint glowing energy reflection", "Khi giới hạn cuối cùng bị phá vỡ, nguồn năng lượng cổ xưa của {subject} chính thức thức tỉnh.", "closeup", "dolly_in", "anamorphic_35mm", "moody_noir", "cyber_hum", False),
            SceneBlueprint(2, "tactile brushed titanium armor plates {product} locking mechanically around {char} forearm with sparks", "Từng lớp giáp cơ khí khóa chặt trong tia lửa điện và bụi chiến trường chân thực.", "extreme_closeup", "orbit_360", "macro_probe", "cyberpunk_neon", "whoosh", False),
            SceneBlueprint(3, "{char} in battle-worn armor standing amid drifting embers in {env}, volumetric backlight beams", "Trận chiến bảo vệ thành trì cuối cùng bắt đầu ngay lúc này!", "wide", "crane_up", "anamorphic_35mm", "cyberpunk_neon", "whoosh", False),
        ],
    ),
    CommercialTemplate(
        template_id="emotional_family_restraint",
        title="15. Phim Cảm Xúc Gia Đình & Thú Cưng (Kỹ Thuật Tiết Chế Nước Mắt)",
        category="Emotional / Storytelling",
        description="Chuẩn ai-shortfilm-prompts: Giữ nguyên một màu nắng ấm xuyên thời gian, kể chuyện bằng kỷ vật nhỏ lay động lòng người.",
        scenes=[
            SceneBlueprint(1, "warm afternoon window light falling on {char} smiling gently beside {product} in cozy home {env}", "Có những điều bình dị quanh {subject} mà phải đi qua nhiều năm tháng ta mới hiểu hết giá trị.", "medium", "static_tripod", "vintage_cooke", "golden_hour", "none", False),
            SceneBlueprint(2, "close-up of {product} resting on worn wooden table as autumn leaves drift outside window of {env}", "Thời gian lặng lẽ trôi qua ngoài khung cửa, nhưng hơi ấm ngày đầu vẫn vẹn nguyên ở đó.", "extreme_closeup", "dolly_in", "vintage_cooke", "golden_hour", "wind_soft", True),
            SceneBlueprint(3, "{char} touching {product} tenderly with glistening eyes that never spill tears in sunlit {env}", "Cảm ơn vì đã luôn là một phần ký ức đẹp nhất trong hành trình này.", "closeup", "pull_back", "portrait_85mm", "golden_hour", "shimmer", False),
        ],
    ),
    CommercialTemplate(
        template_id="fpv_onetake_walkthrough",
        title="16. Cú Máy Bay FPV Liền Mạch Đi Qua Nhiều Điểm Dừng (FPV Route)",
        category="FPV / Immersive",
        description="Chuẩn fpv-immersive-video-prompting: Bay 1 chiều không cắt cảnh xuyên qua không gian và tương tác nhân vật.",
        scenes=[
            SceneBlueprint(1, "first-person FPV glide entering grand entrance of {env}, sunlight beams and floating dust", "Cùng bay xuyên không gian khám phá trọn vẹn thế giới {subject} chỉ trong một cú máy liền mạch.", "wide", "fpv_drone", "ultrawide_16mm", "golden_hour", "whoosh", True),
            SceneBlueprint(2, "continuous FPV approach toward {char} presenting {product} with natural welcoming gesture in {env}", "Điểm dừng trung tâm nơi mọi tinh hoa thiết kế được hội tụ sống động nhất.", "medium", "fpv_drone", "ultrawide_16mm", "golden_hour", "shimmer", False),
            SceneBlueprint(3, "FPV camera soaring out past {env} balcony into sweeping panoramic horizon reveal", "Một trải nghiệm thị giác choáng ngợp từ góc nhìn đầu tiên đến khung hình cuối cùng.", "wide", "fpv_drone", "ultrawide_16mm", "golden_hour", "wind_soft", True),
        ],
    ),
    CommercialTemplate(
        template_id="oriental_wuxia_epic",
        title="17. Cổ Trang / Tiên Hiệp Phương Đông (Sương Núi & Lụa Bay Điện Ảnh)",
        category="Oriental / Wuxia",
        description="Chuẩn Rylaispirit oriental-scene + Trương Nghệ Mưu: Rừng trúc mờ sương, lụa bay ngược sáng, kiếm khí hùng vĩ.",
        scenes=[
            SceneBlueprint(1, "misty mountain pavilion in {env} at dawn, golden crepuscular rays piercing bamboo forest", "Giữa tầng mây bạc ngàn năm, truyền thuyết về {subject} một lần nữa vang vọng khắp sơn cốc.", "wide", "crane_up", "anamorphic_35mm", "golden_hour", "wind_soft", True),
            SceneBlueprint(2, "{char} in flowing eastern silk robes holding {product} as bamboo leaves swirl in morning breeze", "Một ánh nhìn tĩnh tại ẩn chứa nội lực thâm sâu giữa gió núi mây ngàn.", "three_quarter", "orbit_360", "anamorphic_35mm", "golden_hour", "whoosh", False),
            SceneBlueprint(3, "extreme close-up of {product} catching golden dawn rim light amid drifting mist in {env}", "Khí phách anh hùng định đoạt thiên hạ chỉ trong một khoảnh khắc xuất chiêu.", "closeup", "dolly_in", "portrait_85mm", "golden_hour", "shimmer", False),
        ],
    ),
    CommercialTemplate(
        template_id="martial_arts_choreo",
        title="18. Võ Thuật & Hành Động Tốc Độ Cao (Kungfu / Kiếm Hiệp Lực Thật)",
        category="Action / Combat",
        description="Chuẩn higgsfield-seedance2 (05-fight-scenes): Trọng lượng đòn đánh vật lý, bụi nước bắn tung dưới màn mưa.",
        scenes=[
            SceneBlueprint(1, "low-angle hero stance of {char} in rain-drenched courtyard {env}, water droplets trembling on {product}", "Cơn mưa chưa kịp chạm đất thì cuộc đối đầu đỉnh cao quanh {subject} đã bùng nổ.", "three_quarter", "dolly_in", "ultrawide_16mm", "moody_noir", "rain_neon", False),
            SceneBlueprint(2, "{char} executing swift grounded martial strike with {product}, rain spray exploding in 180-degree shutter streak", "Từng chuyển động dứt khoát, uy lực chấn động cả mặt sân đá cổ.", "medium", "tracking_follow", "ultrawide_16mm", "moody_noir", "whoosh", False),
            SceneBlueprint(3, "{char} lowering {product} calmly as rain mist settles around silhouette in {env}", "Đỉnh cao thực lực luôn nằm ở sự tĩnh lặng sau đòn quyết định.", "wide", "pull_back", "anamorphic_35mm", "moody_noir", "rain_neon", False),
        ],
    ),
    CommercialTemplate(
        template_id="faceless_mystery_retention",
        title="19. Kênh Không Lộ Mặt — Bí Ẩn / Lịch Sử / Triết Lý (Faceless 85% Retention)",
        category="Faceless / YouTube & TikTok",
        description="Chuẩn rediumvex (05-faceless-channel): Bóng silhouette chiều sâu điện ảnh tối ưu giữ chân người nghe thuyết minh.",
        scenes=[
            SceneBlueprint(1, "mysterious silhouette of {char} examining glowing artifact {product} inside shadowy archive {env}, dust in light beam", "Ít ai biết đằng sau câu chuyện về {subject} là một quy luật ngầm đã tồn tại suốt hàng thế kỷ.", "wide", "dolly_in", "anamorphic_35mm", "moody_noir", "cyber_hum", False),
            SceneBlueprint(2, "macro close-up of intricate markings on {product} illuminated by warm candle/beam light in {env}", "Khi bóc tách từng chi tiết nhỏ, sự thật hiện ra hoàn toàn trái ngược với những gì số đông vẫn nghĩ.", "extreme_closeup", "dolly_in", "macro_probe", "moody_noir", "shimmer", True),
            SceneBlueprint(3, "lone silhouette of {char} standing before towering illuminated window in {env}, contemplative stillness", "Hãy lưu lại video này và tự mình kiểm chứng quy luật đó ngay hôm nay.", "wide", "pull_back", "anamorphic_35mm", "moody_noir", "wind_soft", False),
        ],
    ),
    CommercialTemplate(
        template_id="before_after_instant",
        title="20. So Sánh Trước – Sau Biến Đổi Tức Thì (Before / After Chốt Đơn)",
        category="E-Commerce / Conversion",
        description="Chuẩn rediumvex (07-before-after): Nêu trực diện vấn đề lộn xộn -> Quét chuyển cảnh sang kết quả hoàn mỹ.",
        scenes=[
            SceneBlueprint(1, "{char} looking frustrated beside dull unorganized setup before using {product} in {env}", "Đừng để tình trạng bất tiện này tiếp tục lấy đi thời gian quý giá của bạn mỗi ngày.", "medium", "static_tripod", "anamorphic_35mm", "daylight_airy", "none", False),
            SceneBlueprint(2, "dynamic whip-transition revealing gleaming {product} transforming {env} into pristine luxury order", "Chỉ ngay khoảnh khắc nâng cấp lên {subject}, toàn bộ không gian và hiệu suất lột xác tức thì!", "medium", "whip_pan", "anamorphic_35mm", "studio_commercial", "whoosh", True),
            SceneBlueprint(3, "{char} smiling with satisfaction enjoying {product} in bright spotless {env}", "Trải nghiệm sự thay đổi rõ rệt ngay từ lần đầu tiên sử dụng {subject} hôm nay!", "closeup", "dolly_in", "portrait_85mm", "golden_hour", "shimmer", False),
        ],
    ),
]


def get_template_by_id(template_id: str) -> CommercialTemplate:
    for tpl in COMMERCIAL_TEMPLATES:
        if tpl.template_id == template_id:
            return tpl
    return COMMERCIAL_TEMPLATES[0]
