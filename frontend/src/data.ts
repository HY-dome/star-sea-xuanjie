export const layers = [
 ['U01','尘微境','微观结构与灵尘'],['U02','星壤境','行星、卫星与生命世界'],
 ['U03','星宫境','恒星系统'],['U04','星簇境','星团与文明集群'],
 ['U05','道云境','星云与空间异常'],['U06','星河境','星系与星河文明'],
 ['U07','万界境','多星系文明体系'],['U08','神庭境','大型星系团与神庭文明'],
 ['U09','超星天域','超星系团及大型宇宙结构'],
 ['U10','诸天长垣','宇宙防线与封印结构'],['U11','现世诸天','可观测宇宙与探索边界']
] as const

export type Body = { entityId?:string; parentId?:string|null; entityType?:string; position?:{x:number;y:number;z:number}; orientation?:{x:number;y:number;z:number;w:number}; stateVersion?:number; name:string; kind:string; distance:number; size:number; color:string; orbit:number; phase:number; description:string }
export const bodies: Body[] = [
 {name:'玄初星',kind:'幻想行星',distance:5.5,size:.24,color:'#69d8ff',orbit:1.15,phase:0,description:'星海玄界核心世界设定，坐标与天文参数待建立。'},
 {name:'天阳',kind:'恒星系统示例',distance:2.3,size:.42,color:'#ffc66d',orbit:.6,phase:1.4,description:'九曜系统之一；当前为概念演示对象。'},
 {name:'太阴',kind:'恒星系统示例',distance:3.7,size:.3,color:'#b5c8ff',orbit:.82,phase:2.4,description:'九曜系统之一；当前为概念演示对象。'},
 {name:'青木',kind:'恒星系统示例',distance:7.4,size:.33,color:'#75e6b1',orbit:1.4,phase:3.5,description:'九曜系统之一；当前为概念演示对象。'},
 {name:'归墟',kind:'异常空间示例',distance:9.2,size:.48,color:'#bd8cff',orbit:1.8,phase:4.5,description:'九曜系统之一；特殊空间参数尚待定义。'}
]
