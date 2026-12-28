# 农情本体候选人工审核清单

> 当前状态：**已按 AI 建议人工确认**。候选不会自动进入正式本体。

- 生成方式：Semantica DBIngestor + OntologyGenerator
- 候选类：21；候选属性：146
- 结构质量门：通过；错误 0，警告 0
- 审核操作：`keep` 保留、`merge` 合并到既有类/属性、`rename` 改名、`drop` 丢弃。
- 机器可读审核文件：`ontology/review/lyg-agri-review.yaml`。

## 候选类

| 类 | 中文名 | 来源表 | 样例数 | 置信度 | AI 建议 | 审核决定 |
|---|---|---|---:|---:|---|---|
| CropSubject | 粮油规模种植主体 | dim_subject, fact_subject_indicator | 6 | 0.98 | 保留 | 按 AI 建议 |
| SourceDocument | 原始数据文件 | dim_file | 22 | 0.99 | 合并到 lyg:Document | 按 AI 建议 |
| AdministrativeRegion | 行政区域 | dim_geo | 16 | 0.96 | 合并到 lyg:Region | 按 AI 建议 |
| Commodity | 粮油作物 | dim_subject, fact_big_grower_crop, fact_density, fact_disaster_summary, fact_pest_weekly | 7 | 0.95 | 合并到 lyg:Commodity | 按 AI 建议 |
| Household | 农情监测户 | dim_household, fact_household_crop | 10 | 0.98 | 保留 | 按 AI 建议 |
| BigGrower | 种粮大户 | dim_big_grower, fact_big_grower_crop | 8 | 0.98 | 保留，父类 CropSubject | 按 AI 建议 |
| AgriInputEnterprise | 农资生产企业 | dim_pesticide_enterprise, fact_pesticide_monthly | 6 | 0.97 | 保留，父类 lyg:Organization | 按 AI 建议 |
| SoilMoistureRecord | 土壤墒情记录 | fact_soil_moisture | 5 | 0.95 | 保留，父类 lyg-econ:Observation | 按 AI 建议 |
| ReportValueRecord | 农情报表指标记录 | fact_report_value | 5 | 0.94 | 保留，父类 lyg-econ:Observation | 按 AI 建议 |
| DisasterEvent | 农业灾害期次 | fact_disaster_summary | 5 | 0.88 | 保留 | 按 AI 建议 |
| PestOccurrence | 病虫发生周报 | fact_pest_weekly | 5 | 0.95 | 保留 | 按 AI 建议 |
| AgriInputStore | 农资经营门店 | fact_pesticide_store | 5 | 0.98 | 保留，父类 lyg:Organization | 按 AI 建议 |
| EnterpriseReport | 农资企业填报记录 | fact_pesticide_monthly | 5 | 0.91 | 保留，父类 lyg-econ:Observation | 按 AI 建议 |
| FertilizerRegistration | 肥料登记记录 | fact_fertilizer_reg | 5 | 0.97 | 保留 | 按 AI 建议 |
| FertilizerUseRecord | 施肥监测记录 | fact_fertilizer_use | 5 | 0.91 | 保留，父类 lyg-econ:Observation | 按 AI 建议 |
| DensityRecord | 种植密度记录 | fact_density | 3 | 0.94 | 保留，父类 lyg-econ:Observation | 按 AI 建议 |
| YieldProject | 单产提升项目 | fact_yield_project | 5 | 0.98 | 保留 | 按 AI 建议 |
| SubjectIndicatorRecord | 规模主体监测指标记录 | fact_subject_indicator | 5 | 0.94 | 保留，父类 lyg-econ:Observation | 按 AI 建议 |
| HouseholdCropRecord | 监测户作物记录 | fact_household_crop | 5 | 0.95 | 保留，父类 lyg-econ:Observation | 按 AI 建议 |
| GrowerCropRecord | 种粮大户作物记录 | fact_big_grower_crop | 5 | 0.95 | 保留，父类 lyg-econ:Observation | 按 AI 建议 |
| MonitorStation | 土壤墒情监测站 | fact_soil_moisture | 2 | 0.96 | 保留 | 按 AI 建议 |

## 候选属性

| 属性 | 类型 | 来源字段 | 来源表 | 置信度 | AI 建议 | 审核决定 |
|---|---|---|---|---:|---|---|
| derivedFrom | object | derivedFrom | dim_big_grower, dim_household, dim_pesticide_enterprise, dim_subject, fact_big_grower_crop, fact_density, fact_disaster_summary, fact_fertilizer_reg, fact_fertilizer_use, fact_household_crop, fact_pest_weekly, fact_pesticide_monthly, fact_pesticide_store, fact_report_value, fact_soil_moisture, fact_subject_indicator, fact_yield_project | 0.960 | 保留 | 按 AI 建议 |
| locatedIn | object | locatedIn | dim_big_grower, dim_geo, dim_household, dim_subject, fact_pesticide_store, fact_soil_moisture, fact_yield_project | 0.960 | 复用 lyg:located_in | 按 AI 建议 |
| aboutCommodity | object | aboutCommodity | dim_subject, fact_big_grower_crop, fact_density, fact_disaster_summary, fact_household_crop, fact_pest_weekly | 0.960 | 复用 lyg:about_commodity | 按 AI 建议 |
| observedIn | object | observedIn | fact_big_grower_crop, fact_household_crop, fact_soil_moisture | 0.960 | 复用 lyg-econ:observed_in | 按 AI 建议 |
| monitoredBy | object | monitoredBy | fact_soil_moisture | 0.960 | 保留 | 按 AI 建议 |
| belongsTo | object | belongsTo | fact_big_grower_crop, fact_household_crop, fact_subject_indicator | 0.960 | 保留 | 按 AI 建议 |
| reportedBy | object | reportedBy | fact_pesticide_monthly | 0.960 | 保留 | 按 AI 建议 |
| name | data | name | dim_pesticide_enterprise, fact_pesticide_store | 0.920 | 丢弃技术/冗余字段 | 按 AI 建议 |
| fileId | data | file_id | dim_big_grower, dim_file, dim_household, dim_pesticide_enterprise, dim_subject, fact_big_grower_crop, fact_density, fact_disaster_summary, fact_fertilizer_reg, fact_fertilizer_use, fact_household_crop, fact_pest_weekly, fact_pesticide_monthly, fact_pesticide_store, fact_report_value, fact_soil_moisture, fact_subject_indicator, fact_yield_project | 0.920 | 丢弃技术/冗余字段 | 按 AI 建议 |
| cropGroup | data | crop_group | dim_subject, fact_subject_indicator | 0.920 | 保留 | 按 AI 建议 |
| county | data | county | dim_big_grower, dim_geo, dim_household, dim_pesticide_enterprise, dim_subject, fact_big_grower_crop, fact_household_crop, fact_pesticide_store, fact_soil_moisture, fact_yield_project | 0.914 | 保留 | 按 AI 建议 |
| town | data | town | dim_geo, dim_household, dim_subject, fact_household_crop, fact_pesticide_store | 0.910 | 保留 | 按 AI 建议 |
| village | data | village | dim_geo, dim_household, dim_subject, fact_household_crop | 0.908 | 保留 | 按 AI 建议 |
| subjectName | data | subject_name | dim_subject, fact_subject_indicator | 0.828 | 保留 | 按 AI 建议 |
| creditCode | data | credit_code | dim_household, dim_subject, fact_pesticide_store | 0.798 | 保留 | 按 AI 建议 |
| legalPerson | data | legal_person | dim_household, dim_subject, fact_fertilizer_reg | 0.852 | 保留 | 按 AI 建议 |
| phone | data | phone | dim_big_grower, dim_household, dim_pesticide_enterprise, dim_subject, fact_fertilizer_reg, fact_pesticide_monthly, fact_pesticide_store | 0.910 | 保留 | 按 AI 建议 |
| subjectType | data | subject_type | dim_household, dim_subject | 0.785 | 保留 | 按 AI 建议 |
| cropType | data | crop_type | dim_subject | 0.906 | 保留 | 按 AI 建议 |
| landTransferArea | data | land_transfer_area | dim_subject | 0.852 | 保留 | 按 AI 建议 |
| landTransferFee | data | land_transfer_fee | dim_subject | 0.830 | 保留 | 按 AI 建议 |
| sowArea | data | sow_area | dim_subject | 0.911 | 保留 | 按 AI 建议 |
| sowDate | data | sow_date | dim_subject | 0.918 | 保留 | 按 AI 建议 |
| plantingMode | data | planting_mode | dim_subject | 0.783 | 保留 | 按 AI 建议 |
| seedUse | data | seed_use | dim_subject | 0.897 | 保留 | 按 AI 建议 |
| seedPrice | data | seed_price | dim_subject | 0.882 | 保留 | 按 AI 建议 |
| seedlingClass1 | data | seedling_class1 | dim_subject | 0.857 | 保留 | 按 AI 建议 |
| seedlingClass2 | data | seedling_class2 | dim_subject | 0.864 | 保留 | 按 AI 建议 |
| seedlingClass3 | data | seedling_class3 | dim_subject | 0.852 | 保留 | 按 AI 建议 |
| density | data | density | dim_subject | 0.884 | 保留 | 按 AI 建议 |
| soilMoisture | data | soil_moisture | dim_subject | 0.893 | 保留 | 按 AI 建议 |
| costPerMu | data | cost_per_mu | dim_subject | 0.886 | 保留 | 按 AI 建议 |
| disasterAffected | data | disaster_affected | dim_subject | 0.839 | 保留 | 按 AI 建议 |
| disasterDamaged | data | disaster_damaged | dim_subject | 0.823 | 保留 | 按 AI 建议 |
| disasterLost | data | disaster_lost | dim_subject | 0.823 | 保留 | 按 AI 建议 |
| pestArea | data | pest_area | dim_subject | 0.846 | 保留 | 按 AI 建议 |
| harvestDate | data | harvest_date | dim_subject | 0.920 | 保留 | 按 AI 建议 |
| totalYield | data | total_yield | dim_household, dim_subject | 0.913 | 保留 | 按 AI 建议 |
| reserveGrain | data | reserve_grain | dim_subject | 0.769 | 保留 | 按 AI 建议 |
| reservePrice | data | reserve_price | dim_subject | 0.742 | 保留 | 按 AI 建议 |
| otherSales | data | other_sales | dim_subject | 0.873 | 保留 | 按 AI 建议 |
| otherPrice | data | other_price | dim_subject | 0.843 | 保留 | 按 AI 建议 |
| regionName | data | region_name | dim_geo | 0.920 | 保留 | 按 AI 建议 |
| householdCnt | data | household_cnt | dim_geo | 0.920 | 保留 | 按 AI 建议 |
| subjectCnt | data | subject_cnt | dim_geo | 0.920 | 保留 | 按 AI 建议 |
| commodityName | data | commodity_name | dim_subject, fact_big_grower_crop, fact_density, fact_disaster_summary, fact_pest_weekly | 0.920 | 保留 | 按 AI 建议 |
| householdName | data | household_name | dim_household, fact_household_crop | 0.876 | 保留 | 按 AI 建议 |
| totalArea | data | total_area | dim_big_grower, dim_household | 0.920 | 保留 | 按 AI 建议 |
| seqNo | data | seq_no | dim_big_grower, fact_subject_indicator | 0.920 | 保留 | 按 AI 建议 |
| growerType | data | grower_type | dim_big_grower | 0.920 | 保留 | 按 AI 建议 |
| growerName | data | grower_name | dim_big_grower, fact_big_grower_crop | 0.920 | 保留 | 按 AI 建议 |
| location | data | location | dim_big_grower | 0.920 | 保留 | 按 AI 建议 |
| idCard | data | id_card | dim_big_grower | 0.670 | 保留 | 按 AI 建议 |
| entId | data | ent_id | dim_pesticide_enterprise | 0.920 | 保留 | 按 AI 建议 |
| address | data | address | dim_pesticide_enterprise, fact_pesticide_monthly, fact_pesticide_store | 0.920 | 保留 | 按 AI 建议 |
| postcode | data | postcode | dim_pesticide_enterprise | 0.920 | 保留 | 按 AI 建议 |
| fax | data | fax | dim_pesticide_enterprise | 0.920 | 保留 | 按 AI 建议 |
| contact | data | contact | dim_pesticide_enterprise, fact_pesticide_monthly, fact_pesticide_store | 0.920 | 保留 | 按 AI 建议 |
| entType | data | ent_type | dim_pesticide_enterprise | 0.920 | 保留 | 按 AI 建议 |
| website | data | website | dim_pesticide_enterprise | 0.920 | 保留 | 按 AI 建议 |
| platformId | data | platform_id | dim_pesticide_enterprise | 0.920 | 保留 | 按 AI 建议 |
| enterpriseName | data | enterprise_name | fact_pesticide_monthly | 0.920 | 保留 | 按 AI 建议 |
| period | data | period | fact_disaster_summary, fact_fertilizer_use, fact_soil_moisture | 0.920 | 保留 | 按 AI 建议 |
| ecoZone1 | data | eco_zone1 | fact_soil_moisture | 0.920 | 保留 | 按 AI 建议 |
| ecoZone2 | data | eco_zone2 | fact_soil_moisture | 0.920 | 保留 | 按 AI 建议 |
| stationCode | data | station_code | fact_soil_moisture | 0.920 | 保留 | 按 AI 建议 |
| stationName | data | station_name | fact_soil_moisture | 0.920 | 保留 | 按 AI 建议 |
| stationAddr | data | station_addr | fact_soil_moisture | 0.920 | 保留 | 按 AI 建议 |
| depth | data | depth | fact_soil_moisture | 0.858 | 保留 | 按 AI 建议 |
| metric | data | metric | fact_disaster_summary, fact_soil_moisture | 0.920 | 保留 | 按 AI 建议 |
| value | data | value | fact_disaster_summary, fact_fertilizer_use, fact_soil_moisture | 0.899 | 保留 | 按 AI 建议 |
| status | data | status | fact_soil_moisture | 0.920 | 保留 | 按 AI 建议 |
| trend | data | trend | fact_soil_moisture | 0.920 | 保留 | 按 AI 建议 |
| categoryCode | data | category_code | fact_report_value | 0.920 | 丢弃技术/冗余字段 | 按 AI 建议 |
| reportNo | data | report_no | fact_report_value | 0.920 | 保留 | 按 AI 建议 |
| reportName | data | report_name | fact_report_value | 0.920 | 保留 | 按 AI 建议 |
| statDate | data | stat_date | fact_report_value | 0.920 | 保留 | 按 AI 建议 |
| indicator | data | indicator | fact_report_value, fact_subject_indicator | 0.920 | 保留 | 按 AI 建议 |
| indentLevel | data | indent_level | fact_report_value | 0.920 | 丢弃技术/冗余字段 | 按 AI 建议 |
| actual | data | actual | fact_report_value | 0.918 | 保留 | 按 AI 建议 |
| lastYear | data | last_year | fact_report_value | 0.915 | 保留 | 按 AI 建议 |
| diff | data | diff | fact_report_value | 0.917 | 保留 | 按 AI 建议 |
| actualText | data | actual_text | fact_report_value | 0.920 | 丢弃技术/冗余字段 | 按 AI 建议 |
| lastYearText | data | last_year_text | fact_report_value | 0.920 | 丢弃技术/冗余字段 | 按 AI 建议 |
| diffText | data | diff_text | fact_report_value | 0.920 | 丢弃技术/冗余字段 | 按 AI 建议 |
| sheetName | data | sheet_name | fact_disaster_summary, fact_yield_project | 0.920 | 丢弃技术/冗余字段 | 按 AI 建议 |
| region | data | region | fact_disaster_summary, fact_fertilizer_use | 0.919 | 保留 | 按 AI 建议 |
| crop | data | crop | fact_big_grower_crop, fact_density, fact_disaster_summary, fact_fertilizer_use, fact_household_crop, fact_pest_weekly | 0.918 | 保留 | 按 AI 建议 |
| disaster | data | disaster | fact_disaster_summary | 0.920 | 保留 | 按 AI 建议 |
| periodStart | data | period_start | fact_pest_weekly | 0.885 | 保留 | 按 AI 建议 |
| periodEnd | data | period_end | fact_pest_weekly | 0.885 | 保留 | 按 AI 建议 |
| pest | data | pest | fact_pest_weekly | 0.920 | 保留 | 按 AI 建议 |
| levelThisWeek | data | level_this_week | fact_pest_weekly | 0.920 | 保留 | 按 AI 建议 |
| levelNextWeek | data | level_next_week | fact_pest_weekly | 0.670 | 保留 | 按 AI 建议 |
| areaCurrent | data | area_current | fact_pest_weekly | 0.695 | 保留 | 按 AI 建议 |
| areaCurrentYoy | data | area_current_yoy | fact_pest_weekly | 0.696 | 保留 | 按 AI 建议 |
| areaNew | data | area_new | fact_pest_weekly | 0.670 | 保留 | 按 AI 建议 |
| areaCum | data | area_cum | fact_pest_weekly | 0.838 | 保留 | 按 AI 建议 |
| areaCumYoy | data | area_cum_yoy | fact_pest_weekly | 0.820 | 保留 | 按 AI 建议 |
| areaNeedControl | data | area_need_control | fact_pest_weekly | 0.803 | 保留 | 按 AI 建议 |
| areaNeedControlYoy | data | area_need_control_yoy | fact_pest_weekly | 0.692 | 保留 | 按 AI 建议 |
| areaControlledWeek | data | area_controlled_week | fact_pest_weekly | 0.802 | 保留 | 按 AI 建议 |
| areaControlledCum | data | area_controlled_cum | fact_pest_weekly | 0.850 | 保留 | 按 AI 建议 |
| controlEffect | data | control_effect | fact_pest_weekly | 0.811 | 保留 | 按 AI 建议 |
| areaStillNeed | data | area_still_need | fact_pest_weekly | 0.811 | 保留 | 按 AI 建议 |
| densityIndex | data | density_index | fact_pest_weekly | 0.920 | 保留 | 按 AI 建议 |
| densityAvg | data | density_avg | fact_pest_weekly | 0.817 | 保留 | 按 AI 建议 |
| densityMax | data | density_max | fact_pest_weekly | 0.812 | 保留 | 按 AI 建议 |
| mainRegion | data | main_region | fact_pest_weekly | 0.791 | 保留 | 按 AI 建议 |
| licenseNo | data | license_no | fact_pesticide_store | 0.920 | 保留 | 按 AI 建议 |
| extraJson | data | extra_json | fact_pesticide_store | 0.920 | 丢弃技术/冗余字段 | 按 AI 建议 |
| year | data | year | fact_fertilizer_use, fact_pesticide_monthly | 0.920 | 保留 | 按 AI 建议 |
| enterprise | data | enterprise | fact_pesticide_monthly | 0.920 | 保留 | 按 AI 建议 |
| entNature | data | ent_nature | fact_pesticide_monthly | 0.920 | 保留 | 按 AI 建议 |
| produceType | data | produce_type | fact_pesticide_monthly | 0.920 | 保留 | 按 AI 建议 |
| regCapital | data | reg_capital | fact_pesticide_monthly | 0.920 | 保留 | 按 AI 建议 |
| inputAmount | data | input_amount | fact_pesticide_monthly | 0.920 | 保留 | 按 AI 建议 |
| staffCount | data | staff_count | fact_pesticide_monthly | 0.920 | 保留 | 按 AI 建议 |
| pesticideStaff | data | pesticide_staff | fact_pesticide_monthly | 0.810 | 保留 | 按 AI 建议 |
| reportDate | data | report_date | fact_pesticide_monthly | 0.920 | 保留 | 按 AI 建议 |
| handleStatus | data | handle_status | fact_fertilizer_reg | 0.920 | 保留 | 按 AI 建议 |
| certNo | data | cert_no | fact_fertilizer_reg | 0.920 | 保留 | 按 AI 建议 |
| issueDate | data | issue_date | fact_fertilizer_reg | 0.920 | 保留 | 按 AI 建议 |
| validUntil | data | valid_until | fact_fertilizer_reg | 0.920 | 保留 | 按 AI 建议 |
| composition | data | composition | fact_fertilizer_reg | 0.920 | 保留 | 按 AI 建议 |
| stdCode | data | std_code | fact_fertilizer_reg | 0.920 | 保留 | 按 AI 建议 |
| company | data | company | fact_fertilizer_reg | 0.920 | 保留 | 按 AI 建议 |
| prodAddress | data | prod_address | fact_fertilizer_reg | 0.920 | 保留 | 按 AI 建议 |
| nutrient | data | nutrient | fact_fertilizer_use | 0.920 | 保留 | 按 AI 建议 |
| density2025 | data | density_2025 | fact_density | 0.920 | 保留 | 按 AI 建议 |
| density2026 | data | density_2026 | fact_density | 0.920 | 保留 | 按 AI 建议 |
| changeValue | data | change_value | fact_density | 0.920 | 保留 | 按 AI 建议 |
| changeRate | data | change_rate | fact_density | 0.920 | 保留 | 按 AI 建议 |
| remark | data | remark | fact_density, fact_subject_indicator | 0.920 | 保留 | 按 AI 建议 |
| task | data | task | fact_yield_project | 0.920 | 保留 | 按 AI 建议 |
| amount | data | amount | fact_yield_project | 0.920 | 保留 | 按 AI 建议 |
| subjectId | data | subject_id | fact_subject_indicator | 0.920 | 保留 | 按 AI 建议 |
| item | data | item | fact_subject_indicator | 0.920 | 保留 | 按 AI 建议 |
| unit | data | unit | fact_subject_indicator | 0.920 | 保留 | 按 AI 建议 |
| valueText | data | value_text | fact_subject_indicator | 0.920 | 保留 | 按 AI 建议 |
| valueNum | data | value_num | fact_subject_indicator | 0.744 | 保留 | 按 AI 建议 |
| isChecked | data | is_checked | fact_subject_indicator | 0.920 | 保留 | 按 AI 建议 |
| householdId | data | household_id | fact_household_crop | 0.920 | 保留 | 按 AI 建议 |
| area | data | area | fact_big_grower_crop, fact_household_crop | 0.919 | 保留 | 按 AI 建议 |
| yield | data | yield | fact_household_crop | 0.918 | 保留 | 按 AI 建议 |
| growerId | data | grower_id | fact_big_grower_crop | 0.920 | 保留 | 按 AI 建议 |

## 数据质量注意事项

- `dim_subject.county` 缺失 21/111；保留为空，不推测归属。
- `fact_soil_moisture.value` 缺失 537/2148，均允许可空；状态行与数值行分开处理。
- `fact_pesticide_monthly.reg_capital` 样例呈 Excel 日期样式，只保留原文并进入复核，不解释为注册资金。
- 遥感测量没有源文件，不生成遥感实体或观测。

审核完成后执行 `.venv/Scripts/python.exe lyg13_ingest/apply_review.py`。

审核人：用户确认（按 AI 建议定稿）；审核时间：2026-12-25T11:26:33+08:00。
