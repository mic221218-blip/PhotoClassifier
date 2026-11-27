"""General photographic subjects and English CLIP captions for offline grouping."""
from dataclasses import dataclass

VERSION = "subjects-zh-en-1"


@dataclass(frozen=True)
class Topic:
    zh: str
    en: str
    prompts: tuple[str, str]


FAMILIES = {
    "people": Topic("人物与活动", "People and activities", ("people are the main subjects", "a photograph focused on people doing something")),
    "animals": Topic("动物", "Animals", ("an animal is the main subject", "an animal photograph with visible wildlife or a pet")),
    "plants": Topic("植物", "Plants", ("a photograph focused on plants or vegetation", "a botanical photograph of living plants")),
    "water": Topic("水景", "Water scenes", ("a photograph focused on a body of water", "water is the main subject of the picture")),
    "built": Topic("建筑与街景", "Architecture and streets", ("architecture or a built environment is the focus", "a photograph of buildings or an urban setting")),
    "sky": Topic("天空与天气", "Sky and weather", ("a photograph in which the sky is the subject", "a view focused on atmospheric or celestial phenomena")),
    "objects": Topic("器物与细节", "Objects and details", ("an inanimate object or exhibit is the subject", "a detail photograph of a human-made object")),
    "land": Topic("自然地貌", "Natural landscapes", ("a photograph of a natural landscape with visible terrain", "a wide view of natural landforms and scenery")),
}

# Each entry has a stable ID, a parent, Chinese and English names, and two
# descriptions of what dominates a frame. No date, place, or folder prompt.
DETAILS = {
    "people": {
        "portrait": Topic("单人肖像", "Individual portrait", ("a portrait photograph of one person", "a single person's face or figure is the main subject")),
        "group_portrait": Topic("合影", "Group portrait", ("a posed group photo", "several people facing the camera together for a group portrait")),
        "candid": Topic("日常人物", "Candid people", ("a candid photograph of people going about daily life", "an unposed documentary photo focused on someone")),
        "sports": Topic("体育运动", "Sports", ("an action photograph of athletes competing in a sport", "people running, jumping, or playing in a sporting event")),
        "performance": Topic("舞台表演", "Stage performance", ("performers singing, acting, or dancing on a stage", "a stage performance photographed from the audience")),
        "ceremony": Topic("典礼与集会", "Ceremonies and gatherings", ("a crowd attending a ceremony or public gathering", "a documentary photo of people at an organized ceremony")),
    },
    "animals": {
        "waterbird": Topic("水鸟", "Waterbirds", ("a waterbird swimming or standing in shallow water", "a photograph focused on a duck, goose, swan or other waterbird")),
        "bird": Topic("陆鸟与飞鸟", "Land birds and birds in flight", ("a bird perched on a branch or flying in the air", "a wildlife photo focused on a land bird")),
        "fish": Topic("鱼与水生动物", "Fish and aquatic animals", ("fish or aquatic animals visible under the water", "a close photograph of aquatic wildlife")),
        "insect": Topic("昆虫与蜘蛛", "Insects and spiders", ("a macro photograph of an insect or spider", "a butterfly, bee, dragonfly or spider is the subject")),
        "pet": Topic("宠物", "Pets", ("a portrait of a domestic cat or dog", "a photograph focused on a pet animal")),
        "wild_mammal": Topic("野生哺乳动物", "Wild mammals", ("a wildlife photograph focused on a wild mammal", "a wild mammal photographed in its habitat")),
    },
    "plants": {
        "flowers": Topic("花卉", "Flowers", ("a close view of flowers in bloom", "a photograph focused on blossoms or a bed of flowers")),
        "trees": Topic("树木与林地", "Trees and woodland", ("a photograph focused on trees or their canopy", "a view through woodland with tree trunks and branches")),
        "leaves": Topic("枝叶细节", "Foliage details", ("a close-up of leaves or plant stems", "leaf shapes and textures dominate a botanical photograph")),
        "grass": Topic("草地与草本", "Grasses and meadows", ("a meadow or open grassy field as the main subject", "a photograph focused on grasses or reeds")),
        "fruit": Topic("果实与种子", "Fruit and seeds", ("fruit or seed pods growing on a plant", "a close-up botanical photograph of fruit or seeds on a stem")),
        "fungi": Topic("菌菇", "Fungi", ("mushrooms growing in nature", "a close photograph focused on fungi")),
    },
    "water": {
        "still_water": Topic("湖泊与池塘", "Lakes and ponds", ("a view focused on a lake or quiet pond", "a photograph dominated by inland still water with its shore")),
        "flowing_water": Topic("溪流与瀑布", "Streams and waterfalls", ("a stream, rapids or a waterfall as the main subject", "flowing water cascading over rocks in a photograph")),
        "river": Topic("河流与运河", "Rivers and canals", ("a wide river or canal running through the frame", "a photograph focused on a large river and its banks")),
        "sea": Topic("海岸与海浪", "Coasts and waves", ("ocean waves or a rocky coastline are the main subject", "a scenic photograph of the sea at the shore")),
        "reflection": Topic("水面倒影", "Water reflections", ("a distinct reflection mirrored in the surface of water", "a photograph focused on reflected shapes or colors in water")),
        "boats": Topic("船只", "Boats", ("a photograph with a boat or ship as the main subject", "a vessel floating on the water in a nautical photograph")),
    },
    "built": {
        "heritage": Topic("历史建筑", "Historic architecture", ("a photograph of a historic building, temple or old fortification", "traditional architecture dominates the frame")),
        "pavilion": Topic("亭阁与廊道", "Pavilions and covered walkways", ("an open-sided pavilion with a roof and columns is the main subject", "a photograph focused on a covered arcade or colonnade")),
        "modern": Topic("现代建筑", "Modern architecture", ("a photograph focused on one modern building or skyscraper", "a contemporary architectural facade is the main subject")),
        "skyline": Topic("城市天际线", "City skylines", ("an urban skyline composed of many buildings", "a cityscape showing multiple buildings together across the horizon")),
        "street": Topic("街道与巷道", "Streets and alleys", ("a photograph looking along a city street or alley", "a street scene showing the road and buildings on either side")),
        "bridge": Topic("桥梁", "Bridges", ("an architectural photograph with a bridge as the main subject", "a prominent bridge crossing between two banks")),
        "interior": Topic("室内空间", "Interiors", ("an interior architecture photograph of a room or hall", "an indoor view focused on the space inside a building")),
        "transport": Topic("车辆与轨道交通", "Vehicles and trains", ("a car, bus, bicycle or train is the subject of the picture", "a close photograph showing road or rail vehicles")),
        "garden": Topic("园林与庭院", "Gardens and courtyards", ("a landscaped garden with designed paths and planted beds", "a photograph of the layout of a formal courtyard or garden")),
    },
    "sky": {
        "clouds": Topic("云层与晴空", "Clouds and blue sky", ("a photograph focused on clouds in a daytime sky", "blue sky and sunlit cloud formations fill the picture")),
        "dawn_dusk": Topic("日出与日落", "Sunrises and sunsets", ("the sun rising or setting near the horizon", "a photograph focused on a dawn or sunset sky lit with warm colors")),
        "storm": Topic("风雨与雾", "Storms and fog", ("a photograph showing a storm, rain or fog as the main subject", "dramatic storm clouds or dense mist dominate the scene")),
        "moon": Topic("月亮", "The moon", ("the moon is the principal subject against the sky", "a photograph focused on the full moon or a lunar crescent")),
        "stars": Topic("星空", "Starry skies", ("a sky full of stars or the Milky Way", "an astrophotography image focused on the starry night sky")),
        "fireworks": Topic("烟花", "Fireworks", ("fireworks exploding against the night sky", "a photograph focused on bright pyrotechnic bursts")),
    },
    "objects": {
        "sculpture": Topic("雕塑与装置", "Sculpture and installations", ("a sculpture, statue or art installation is the main subject", "a photograph focused on a three-dimensional work of art")),
        "sign": Topic("招牌与文字", "Signs and lettering", ("a sign, inscription or lettering is the main subject", "a close photograph of writing on a plaque, sign or monument")),
        "exhibit": Topic("展品与工艺品", "Exhibits and crafts", ("a museum artifact or handmade object displayed as an exhibit", "a photograph focused on ceramics, crafts or a historical object on display")),
        "food": Topic("食物与饮品", "Food and drinks", ("a photograph focused on a dish of food or a drink", "food or a beverage prepared and presented to the camera")),
        "still_life": Topic("静物与日用品", "Still life and everyday objects", ("a still life photograph of ordinary objects", "an everyday item photographed as the main subject")),
        "surface": Topic("材质与纹理", "Materials and textures", ("a close-up of a material surface showing its texture", "a detail photo dominated by a repeating surface pattern")),
    },
    "land": {
        "mountains": Topic("山地与丘陵", "Mountains and hills", ("a landscape photograph focused on mountains or hills", "mountain ridges or hills are the main subjects")),
        "rocks": Topic("岩石与崖壁", "Rocks and cliffs", ("a photograph focused on rocks or a cliff face", "a natural rock formation fills most of the frame")),
        "fields": Topic("田野与乡间", "Fields and countryside", ("a wide countryside view across farmland or open fields", "a landscape focused on agricultural fields and rural terrain")),
        "snow": Topic("雪景与冰", "Snow and ice", ("snow or ice is the main subject of a photograph", "a snow-covered or frozen natural landscape")),
    },
}

# Co-subjects must come from these parent pairs and pass opposing-view tests.
CO_SUBJECTS = {
    frozenset(pair) for pair in (
        ("people", "built"), ("people", "objects"), ("people", "plants"), ("people", "animals"),
        ("animals", "plants"), ("animals", "water"), ("animals", "sky"),
        ("plants", "built"), ("plants", "water"), ("plants", "objects"),
        ("built", "water"), ("built", "sky"), ("built", "objects"), ("built", "land"),
        ("water", "sky"), ("water", "land"), ("sky", "land"),
    )
}

UNCLEAR = Topic("主体不明", "Unclear subject", ("an incidental snapshot with no clear subject", "an out of focus or indistinct image with no obvious subject"))
